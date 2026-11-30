"""Bridge to the kordoc document engine (MIT, chrisryugj/kordoc), used as-is.

kordoc is a Node program. We call its CLI as a subprocess with KORDOC_OFFLINE=1 so it
never downloads models or contacts the network. Lookup order for the CLI:
  1. DOCASSIST_KORDOC (path to dist/cli.js)
  2. <app root>/vendor/kordoc/node_modules/kordoc/dist/cli.js  (pinned, see vendor/kordoc)
Lookup order for node: DOCASSIST_NODE -> <app root>/vendor/node/node.exe -> PATH.
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

from .config import APP_ROOT, get_settings
from .models import Block, ParsedDoc

SUPPORTED_EXT = {".hwp", ".hwpx", ".pdf", ".docx", ".xlsx", ".xls", ".pptx", ".png", ".jpg", ".jpeg", ".webp"}


class KordocUnavailable(RuntimeError):
    pass


def _node() -> str:
    s = get_settings()
    if s.node_exe:
        return s.node_exe
    bundled = APP_ROOT / "vendor" / "node" / "node.exe"
    if bundled.exists():
        return str(bundled)
    found = shutil.which("node")
    if not found:
        raise KordocUnavailable("문서 엔진을 실행할 파일이 없습니다. 프로그램을 끄고 전송본을 다시 풀어 설치한 뒤 실행하세요.")
    return found


def _cli() -> str:
    s = get_settings()
    if s.kordoc_cli:
        return s.kordoc_cli
    pinned = APP_ROOT / "vendor" / "kordoc" / "node_modules" / "kordoc" / "dist" / "cli.js"
    if pinned.exists():
        return str(pinned)
    raise KordocUnavailable(
        "문서 엔진(kordoc)이 설치되어 있지 않습니다. 프로그램을 끄고 전송본을 다시 풀어 설치한 뒤 실행하세요."
    )


def _env() -> dict[str, str]:
    env = dict(os.environ)
    env["KORDOC_OFFLINE"] = "1"
    env.setdefault("NO_UPDATE_NOTIFIER", "1")
    # The distribution bundles the PP-OCR models (kordoc reads <cache>/ppocr). Offline kordoc never
    # downloads them, so without this OCR of scanned pages would silently do nothing on a new PC.
    bundled_models = APP_ROOT / "vendor" / "kordoc_models"
    if bundled_models.is_dir():
        env["KORDOC_MODEL_CACHE"] = str(bundled_models)
    return env


GUARD_LINE = "[docassist-netguard] "


def guard_path() -> Path:
    """Node preload guard (docassist/guards/offline-guard.cjs); bundled with the app like web/."""
    return APP_ROOT / "docassist" / "guards" / "offline-guard.cjs"


def node_command(args: list[str]) -> list[str]:
    """`node --require <offline guard> <args...>`: every node process we start refuses non-loopback
    network access (see the guard file). Without the guard file node still runs offline
    (KORDOC_OFFLINE=1); the self-test reports the missing guard as a failure."""
    cmd = [_node()]
    g = guard_path()
    if g.is_file():
        cmd += ["--require", str(g)]
    return [*cmd, *args]


def split_guard_lines(stderr: str | None) -> tuple[str, list[dict[str, Any]]]:
    """Remove the guard's report lines from node's stderr and return them parsed."""
    keep: list[str] = []
    events: list[dict[str, Any]] = []
    for line in (stderr or "").splitlines(keepends=True):
        i = line.find(GUARD_LINE)
        if i < 0:
            keep.append(line)
            continue
        if i > 0:
            keep.append(line[:i] + "\n")
        try:
            ev = json.loads(line[i + len(GUARD_LINE):])
        except json.JSONDecodeError:
            ev = {"kind": "node.unreadable", "target": ""}
        if isinstance(ev, dict):
            events.append(ev)
    return "".join(keep), events


def record_guard_events(events: list[dict[str, Any]]) -> None:
    from . import netguard

    for ev in events:
        if ev.get("kind") == "child":
            netguard.note_child(str(ev.get("program") or ""), [], source="node",
                                network_flags=bool(ev.get("flags")) or None)
        else:
            netguard.record_external(str(ev.get("kind") or "node"), str(ev.get("target") or ""), source="node",
                                     caller=f"node pid {ev.get('pid', '')}".strip())


def run_cli(args: list[str], timeout: int = 180, input_text: str | None = None) -> subprocess.CompletedProcess:
    cmd = node_command([_cli(), *args])
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        env=_env(),
        input=input_text,
    )
    proc.stderr, events = split_guard_lines(proc.stderr)
    record_guard_events(events)
    return proc


# Deliberate external attempts from a guarded node process (self-test). The script first checks that
# the guard is loaded and refuses these targets; it never attempts anything without the guard.
_NODE_PROBE = r"""
const g = globalThis[Symbol.for('docassist.netguard')];
if (!g || g.isLocal('1.1.1.1') || g.isLocal('example.com')) {
  process.stdout.write(JSON.stringify({guard: false})); process.exit(3);
}
const net = require('net'), dns = require('dns'), https = require('https');
const wait = (p) => Promise.race([p, new Promise((r) => setTimeout(() => r({timeout: true}), 8000).unref())]);
const code = (e) => (e && ((e.cause && e.cause.code) || e.code)) || String(e);
(async () => {
  const out = {guard: true};
  out.node_fetch = await wait(fetch('https://example.com/').then(() => ({ok: true}), (e) => ({error: code(e)})));
  out.node_connect = await wait(new Promise((r) => {
    const s = net.connect(443, '1.1.1.1');
    s.on('connect', () => { r({ok: true}); s.destroy(); });
    s.on('error', (e) => r({error: code(e)}));
  }));
  out.node_dns = await wait(new Promise((r) => dns.lookup('example.com', (e) => r(e ? {error: code(e)} : {ok: true}))));
  out.node_https = await wait(new Promise((r) => {
    const q = https.get('https://example.com/', (res) => { r({ok: true}); res.resume(); });
    q.on('error', (e) => r({error: code(e)}));
  }));
  process.stdout.write(JSON.stringify(out));
})();
"""
_NODE_PROBE_TARGETS = {"node_fetch": "fetch https://example.com/", "node_connect": "net.connect 1.1.1.1:443",
                       "node_dns": "dns.lookup example.com", "node_https": "https.get https://example.com/"}


def probe_node_guard(timeout: int = 40) -> list[dict[str, Any]]:
    """Run the deliberate attempts in a node process with the offline guard; each must be refused."""
    rows = [{"name": n, "target": t, "result": "skipped", "ok": False} for n, t in _NODE_PROBE_TARGETS.items()]
    if not guard_path().is_file():
        for r in rows:
            r["note"] = "문서 엔진 차단 장치 파일이 없습니다. 배포본을 다시 받아 설치하세요."
        return rows
    t0 = time.perf_counter()
    proc = subprocess.run(node_command(["-e", _NODE_PROBE]), capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=timeout, env=_env())
    ms = round((time.perf_counter() - t0) * 1000, 1)
    _, events = split_guard_lines(proc.stderr)
    record_guard_events(events)
    try:
        out = json.loads(proc.stdout.strip() or "{}")
    except json.JSONDecodeError:
        out = {}
    reported = [e for e in events if e.get("kind") != "child"]
    for r in rows:
        r["ms"] = ms
        if not out.get("guard"):
            r["note"] = "문서 엔진 차단 장치가 켜지지 않아 시도하지 않았습니다. 배포본을 다시 설치하세요."
            continue
        got = out.get(r["name"]) or {}
        if got.get("error") == "EDOCASSIST_OFFLINE":
            r.update(result="blocked", ok=True)
        elif got.get("ok"):
            r.update(result="not_blocked")
        else:
            r.update(result="failed_other", error=str(got.get("error") or got)[:80])
        r["recorded"] = bool(reported)
        r["ok"] = r["ok"] and r["recorded"]
    return rows


def available() -> bool:
    try:
        return run_cli(["--version"], timeout=30).returncode == 0
    except (KordocUnavailable, OSError, subprocess.TimeoutExpired):
        return False


def _table_cells(table: dict[str, Any]) -> list[list[str]]:
    return [[(cell or {}).get("text", "") for cell in r] for r in table.get("cells", [])]


def _table_text(cells: list[list[str]]) -> str:
    return "\n".join(" | ".join(c.strip() for c in r) for r in cells)


def _blocks_from_json(data: dict[str, Any]) -> tuple[list[Block], list[int]]:
    """(blocks, pages holding an OCR line that could not be placed in any block: _mark_ocr). An image block is
    kept even without text (its page holds something the engine did not read as text)."""
    out: list[Block] = []
    seq_by_page: dict[int, int] = {}

    def add(b: dict[str, Any], kind: str, text: str, table: list[list[str]] | None = None) -> None:
        page = int(b.get("pageNumber") or 1)
        seq_by_page[page] = seq_by_page.get(page, 0) + 1
        bbox = b.get("bbox")
        if bbox:
            bbox = {k: float(bbox[k]) for k in ("x", "y", "width", "height") if k in bbox}
        block = Block(page=page, seq=seq_by_page[page], kind=kind, text=text, table=table, bbox=bbox)
        if ((b.get("style") or {}).get("fontName") or "") == "ocr" and text:
            # kordoc marks the paragraphs its OCR produced with the font name «ocr»
            block.styled = False
            block.ocr_spans = [[0, len(text)]]
        out.append(block)

    for b in data.get("blocks", []):
        kind = b.get("type", "other")
        if kind == "table" and b.get("table"):
            cells = _table_cells(b["table"])
            add(b, "table", _table_text(cells), cells)
        elif kind == "list" and b.get("items"):
            items = b["items"]
            text = "\n".join(i.get("text", "") if isinstance(i, dict) else str(i) for i in items)
            add(b, "list", text)
        else:
            text = b.get("text") or ""
            if text.strip() or kind == "image":
                add(b, kind, text)
    unplaced = _mark_ocr(out, data.get("ocrLines") or [])
    return out, unplaced


_SQUASH_RE = re.compile(r"[\s|/·.,:()\-]")


def _squash(s: str) -> str:
    return _SQUASH_RE.sub("", s or "")


def squash_map(text: str) -> tuple[str, list[int]]:
    """(text without spaces and punctuation, original index of each kept character)."""
    keep = [(i, ch) for i, ch in enumerate(text or "") if not _SQUASH_RE.match(ch)]
    return "".join(ch for _, ch in keep), [i for i, _ in keep]


def _merge_spans(spans: list[list[int]]) -> list[list[int]]:
    out: list[list[int]] = []
    for s, e in sorted(spans):
        if out and s <= out[-1][1]:
            out[-1][1] = max(out[-1][1], e)
        else:
            out.append([s, e])
    return out


def _line_box(ln: dict[str, Any], page: dict[str, Any]) -> tuple[float, float, float, float] | None:
    """An OCR line's ink box in PDF points with the origin bottom left (the blocks' `bbox` frame): (x0, y0, x1,
    y1). kordoc gives raster pixels at `scale` px/pt, origin top left, possibly on a deskewed raster
    (`deskewAngle`, turned back here). None when the page carries no scale or the line no box."""
    box, scale = ln.get("box"), float(page.get("scale") or 0)
    if not box or scale <= 0:
        return None
    try:
        x, y, w, h = (float(box[k]) for k in ("x", "y", "w", "h"))
    except (KeyError, TypeError, ValueError):
        return None
    pts = [(x, y), (x + w, y), (x, y + h), (x + w, y + h)]
    angle = math.radians(float(page.get("deskewAngle") or 0.0))
    if angle:
        cx, cy = (float(page.get("width") or 0) - 1) / 2, (float(page.get("height") or 0) - 1) / 2
        cos, sin = math.cos(angle), math.sin(angle)
        pts = [(cx + (px - cx) * cos - (py - cy) * sin, cy + (px - cx) * sin + (py - cy) * cos) for px, py in pts]
    height_pt = float(page.get("height") or 0) / scale
    xs = [px / scale for px, _ in pts]
    ys = [height_pt - py / scale for _, py in pts]
    return min(xs), min(ys), max(xs), max(ys)


def _overlap(box: tuple[float, float, float, float], bbox: dict[str, float] | None) -> float:
    """Share of the OCR line box that lies inside the block's box (0 when the block has no box)."""
    if not bbox or "x" not in bbox:
        return 0.0
    bx0, by0 = float(bbox["x"]), float(bbox["y"])
    bx1, by1 = bx0 + float(bbox.get("width") or 0), by0 + float(bbox.get("height") or 0)
    x0, y0, x1, y1 = box
    w, h = max(0.0, min(x1, bx1) - max(x0, bx0)), max(0.0, min(y1, by1) - max(y0, by0))
    area = max(1e-6, (x1 - x0) * (y1 - y0))
    return (w * h) / area


def _in_order(line: str, body: str) -> bool:
    """Every character of `line` occurs in `body` in the same order, gaps allowed (a line kordoc split over table
    cells with another column between them)."""
    rest = iter(body)
    return all(ch in rest for ch in line)


def _place_marks(raw: str, pblocks: list[Block], under: set[int], spans: dict[int, list[list[int]]],
                 confs: dict[int, list[float]], conf: float) -> bool:
    """Place an OCR line of punctuation only («.», «,», «-») by its position (`under`: the blocks its box overlaps;
    empty when positions cannot be compared): every occurrence of it in those blocks becomes an OCR span (a value
    that overlaps it is OCR-derived); found in none of them, the whole blocks under it are marked. False when it
    cannot be placed at all (no position, or under no block): the caller marks the page unverified. Punctuation
    alone never makes a whole block OCR-derived (it adds no covered characters)."""
    if not under:
        return False
    hit = False
    for bi in sorted(under):
        for m in re.finditer(re.escape(raw), pblocks[bi].text or ""):
            spans[bi].append([m.start(), m.end()])
            hit = True
    if not hit:
        for bi in sorted(under):
            spans[bi].append([0, len(pblocks[bi].text or "")])
    for bi in sorted(under):
        confs[bi].append(conf)
    return True


def _mark_ocr(blocks: list[Block], ocr_pages: list[dict[str, Any]], min_cover: float = 0.5) -> list[int]:
    """Record which text was recognised from a scanned area (kordoc `--ocr-lines`). Returns the pages holding an
    OCR line that could not be placed in any block (the document records them; rules._unread_markers turns them
    into an «unverified content» marker, so a «not found» over that page is held).

    kordoc OCRs image-only regions and merges the result into ordinary blocks, so the trace is the OCR line list
    per page, with each line's position. Every kept line counts, one character long or more (a digit OCR'd into
    a typed «안전요원 수: _ 명» is the value), and a line of punctuation only too («.» of «1.2억 원»):
    it is placed by position alone (`_place_marks`). A line is looked for in the page's text read in block order with
    spaces and punctuation ignored, so a line kordoc split over two paragraphs is found across them; the
    characters it covers become character ranges of those blocks (`ocr_spans`), so a value read from such a
    line is marked even when the rest of its block is typed (extract.py). Position decides where a line is:
    when the line has a box and the blocks have boxes, only an occurrence in a block under the line's box
    counts (the same words typed elsewhere on the page stay typed); without positions only a text of two
    characters or more can be placed by itself. A line that is not found that way marks whole blocks (unknown
    which part, so all of it): the blocks its box lies in, else, where position cannot rule a block out, the
    blocks that hold its characters in order (table cells with a column between). A line placed nowhere leaves
    its page «unplaced»: its text is in no block (e.g. dropped as a running header), so no value rests on it, but
    a search over that page cannot be trusted. A block counts as OCR-derived as a whole (`styled` False) when
    OCR lines cover at least half of its characters."""
    pages = {}
    unplaced: set[int] = set()
    for p in ocr_pages:
        pages.setdefault(int(p.get("pageNumber") or 1), []).append(p)
    for page_no, entries in pages.items():
        pblocks = [b for b in blocks if b.page == page_no]
        if not pblocks:  # no text on the page at all: it is unread content already (rules._blank_page)
            continue
        flat: list[str] = []
        owner: list[tuple[int, int]] = []  # (block index, character index in the block text) per flat character
        for bi, b in enumerate(pblocks):
            body, index = squash_map(b.text)
            flat.extend(body)
            owner.extend((bi, i) for i in index)
        text = "".join(flat)
        spans: dict[int, list[list[int]]] = {bi: [list(s) for s in (b.ocr_spans or [])] for bi, b in enumerate(pblocks)}
        covered: dict[int, set[int]] = {bi: set() for bi in range(len(pblocks))}
        confs: dict[int, list[float]] = {bi: [] for bi in range(len(pblocks))}

        def whole(bi: int, conf: float) -> None:
            spans[bi].append([0, len(pblocks[bi].text)])
            covered[bi].update(range(len(pblocks[bi].text)))
            confs[bi].append(conf)

        for page in entries:
            for ln in page.get("lines", []):
                if ln.get("dropped"):  # low confidence: kordoc kept it out of the blocks
                    continue
                raw = re.sub(r"\s+", "", str(ln.get("text") or ""))
                t = _squash(raw)
                conf = float(ln.get("confidence") or 0.0)
                box = _line_box(ln, page)
                boxed = bool(box) and any(b.bbox for b in pblocks)  # positions can be compared on this page
                under = {bi for bi, b in enumerate(pblocks) if box and _overlap(box, b.bbox) > 0}
                if not t:
                    if raw:  # punctuation only («.», «,», «-»): a decimal point can decide a value
                        if not _place_marks(raw, pblocks, under if boxed else set(), spans, confs, conf):
                            unplaced.add(page_no)
                    continue
                # blocks position cannot rule out: without a box of their own, or every block when it cannot decide
                unknown = {bi for bi, b in enumerate(pblocks) if not b.bbox} if boxed else set(range(len(pblocks)))
                found = False
                start = text.find(t)
                while start >= 0:
                    hit = owner[start:start + len(t)]
                    touched = {bi for bi, _ in hit}
                    if touched & under or (len(t) >= 2 and touched & unknown):
                        found = True
                        for bi in touched:
                            idx = [i for b2, i in hit if b2 == bi]
                            spans[bi].append([min(idx), max(idx) + 1])
                            covered[bi].update(idx)
                            confs[bi].append(conf)
                    start = text.find(t, start + 1)
                if found:
                    continue
                # the line is in these blocks, its text could not be placed: the whole blocks
                place = [bi for bi in sorted(under) if _overlap(box, pblocks[bi].bbox) >= 0.5] or sorted(under)
                if not place:
                    place = [bi for bi in sorted(unknown) if _in_order(t, squash_map(pblocks[bi].text)[0])]
                for bi in place:
                    whole(bi, conf)
                if not place:
                    unplaced.add(page_no)
        for bi, b in enumerate(pblocks):
            if not spans[bi]:
                continue
            b.ocr_spans = _merge_spans(spans[bi])
            body, index = squash_map(b.text)
            if body and confs[bi] and sum(1 for i in index if i in covered[bi]) / len(body) >= min_cover:
                b.styled = False
                b.ocr_confidence = round(sum(confs[bi]) / len(confs[bi]), 3)
    return sorted(unplaced)


# Every warning code kordoc 4.22.16 can emit (its `WarningCode` union in dist/index.d.ts; the parsers emit these and
# no other), by whether text of the document may be missing from what DocAssist reads ("loss") or not ("benign").
# A code not in this table, or a warning without a code, is text loss (fail closed: a newer engine's new warning
# never makes an unread part look read).
WARNING_CLASS: dict[str, str] = {
    "SKIPPED_IMAGE": "loss",        # an image or image region not read: not extracted (missing BinData, unknown or
                                    # oversized image, external link, failed extraction), a large image region (5% of
                                    # the page or more) without a text layer that OCR did not read, the image cap
    "SKIPPED_OLE": "loss",          # an embedded OLE object (a spreadsheet, a chart) not read
    "TRUNCATED_TABLE": "loss",      # a table over the size limit, skipped or cut to its first rows
    "OCR_FALLBACK": "loss",         # declared by 4.22.16 but not emitted; counted as loss should a parser emit it
    "UNSUPPORTED_ELEMENT": "loss",  # text of an unsupported control, a chart or SmartArt not read
    "BROKEN_ZIP_RECOVERY": "loss",  # a damaged HWPX/DOCX package read in recovery mode: parts may be missing
    "MALFORMED_XML": "loss",        # XML errors in the document: part of its content may be missing
    "PARTIAL_PARSE": "loss",        # a page, section, sheet or stream failed; footnotes or numbering dropped; OCR run
                                    # at a reduced resolution or with too many boxes (small text lost)
    "LENIENT_CFB_RECOVERY": "loss", # a damaged HWP container read leniently
    "NEEDS_OCR": "loss",            # a page (or an image-based PDF) needs OCR that did not run
    "OCR_FAILED": "loss",           # OCR failed, could not start, or found nothing on a page or a picture
    "OCR_LOW_CONF": "loss",         # low-confidence OCR lines dropped
    "COM_EMPTY": "loss",            # the Hancom COM fallback extracted no text
    "DRM_COM_FALLBACK": "loss",     # a DRM document read through Hancom COM: tables and layout not kept
    "OCR_APPLIED": "benign",        # OCR ran on N pages (information; what it read carries OCR provenance)
    "HIDDEN_TEXT_FILTERED": "benign",  # memos, hidden comments, tracked deletions, hidden PDF text, a hidden slide,
                                       # running headers and footers: not content of the printed document
    "PAGE_BOUNDARY_APPROXIMATE": "benign",  # only with a page filter, which DocAssist never passes
}
# A SKIPPED_IMAGE about a drawing shape that holds neither a picture nor a text box (kordoc checked both: a line, a
# rectangle, an arrow) is no unread content.
_BENIGN_MESSAGES = {"SKIPPED_IMAGE": ("스킵된 요소",)}
# kordoc's per-document image cap («이미지 추출 상한 도달 (200개/128MB) — 이후 이미지 생략»): every image after it is
# skipped silently, on any later page, so the whole document is in doubt.
IMAGE_CAP_WARNING = "이미지 추출 상한"
# File types whose warning pages are real pages (PDF pages, an image). In HWP/HWPX/DOCX/XLSX/PPTX a warning's «page»
# is a section, sheet or slide, so a text-loss warning there puts the document in doubt.
PAGED_TYPES = frozenset({"pdf", "image"})
# Which pictures may hold text nobody read (`unread_state`; an earlier revision, lead decision J-6). Size or repetition alone never
# clears a picture: a picture whose content was not read marks its page unless it is decoration, which needs BOTH
#   - band: its place is known to lie in the page's header or footer band (the top or bottom DECORATION_BAND of the
#     page). kordoc 4.22.16 gives pictures no position (PDF, HWP, DOCX …): they always count. In an HWPX package each
#     use of a picture can be found (`hwpx_image_places`): a use inside a header or footer (`hp:header`, `hp:footer`;
#     kordoc reads their text apart and sweeps their pictures to the end of the document) lies in that band; a use in
#     the body has no page position here and counts;
#   - and small or repeated: small is below SMALL_IMAGE_PX in both directions by the pixels of the image bytes kordoc
#     ships (`images[].data`, or the image file in the output folder) and, for HWPX, every use of it shown below
#     IMAGE_SHARE of its page (its displayed size `hp:sz`, then `hp:curSz`, then `hp:orgSz`, against the page; any use
#     of unknown size makes the picture's size unknown, reviewer A 4); repeated is on every page of a document of several
#     pages.
# 2% of an A4 page (about 10,000 pt², e.g. 5.6 × 1.8 cm) is the size below which kordoc itself treats a PDF image region
# as decoration. The pictures found to be decoration are recorded (`decoration`) for the D-02 reader, which holds a
# completion sentence beside any other picture of its section (rules._section_holds).
# A PDF picture is read when kordoc OCR'd its whole page (an `ocrLines` entry for the page without `regionsOnly`:
# a page with little text is rendered and read whole). On a page where kordoc OCR'd only regions (`regionsOnly`:
# uncovered regions of 5% of the page or more) or nothing, a picture counts: the regions read cannot be told from
# the ones skipped, and a region between 2% and 5% is neither read nor reported
# (tests/fixtures/kordoc_ocr/mixed_two_column.json).
IMAGE_SHARE = 0.02
SMALL_IMAGE_PX = 200
DECORATION_BAND = 0.12
# Parse revision (pipeline.PARSE_REV) since which blank pages are recorded only when no warning names them; 5
#: every text-loss code of WARNING_CLASS vetoes a blank page. A record made before is not trusted:
# rules._blank_pages ignores it until the document is read again.
BLANK_PAGES_REV = 5
_IMAGE_MARK = re.compile(r"!\[image\]\(([^)]+)\)")


def warning_class(w: Any) -> str:
    """«loss» or «benign» for one kordoc warning (WARNING_CLASS; unknown codes and warnings without a code: loss)."""
    if not isinstance(w, dict):
        return "loss"
    code = str(w.get("code") or "")
    cls = WARNING_CLASS.get(code, "loss")
    if cls == "loss" and str(w.get("message") or "").startswith(_BENIGN_MESSAGES.get(code, ())):
        return "benign"
    return cls


def _page_of(w: dict[str, Any]) -> int:
    try:
        return int(w.get("page") or 0)
    except (TypeError, ValueError):
        return 0


def _image_names(b: dict[str, Any]) -> list[str]:
    """The pictures a kordoc block shows: an image block, or «![image](…)» references in text and table cells."""
    if b.get("type") == "image":
        return [str(b.get("text") or "")]
    if b.get("type") == "table" and b.get("table"):
        return [n for row in _table_cells(b["table"]) for c in row for n in _IMAGE_MARK.findall(c or "")]
    return _IMAGE_MARK.findall(str(b.get("text") or ""))


def unread_state(data: dict[str, Any], image_places: dict[str, list[dict[str, Any]]] | None = None,
                 image_px: dict[str, tuple[int, int]] | None = None) -> dict[str, Any]:
    """What kordoc saw but DocAssist cannot read, recorded at parse: {"doc": [codes], "pages": {"<page>":
    [codes]}}, and "decoration": [picture names] when some picture is decoration. A text-loss warning
    (`warning_class`) names its page in a PDF or image, and the document otherwise (no page, the image cap, or a format
    whose «page» is a section). A picture that may hold text and was not read marks its page with «IMAGE», typed text
    on the page or not, unless it is decoration (J-6, see DECORATION_BAND above: in the header or footer band by
    `image_places`, AND small by its pixels `image_px` and, for HWPX, its displayed size, or repeated on every page);
    in a PDF not when kordoc OCR'd its whole page, while a page kordoc OCR'd only in regions counts. Blank pages are
    kept apart (`_blank_pages`)."""
    ftype = str(data.get("fileType") or "").lower()
    paged = ftype in PAGED_TYPES or (not ftype and bool(data.get("pageQuality")))  # page quality: a PDF
    doc: list[str] = []
    pages: dict[str, list[str]] = {}

    def mark(page: int, code: str) -> None:
        codes = pages.setdefault(str(page), [])
        if code not in codes:
            codes.append(code)

    for w in data.get("warnings") or []:
        if warning_class(w) != "loss":
            continue
        code = str(w.get("code") or "UNKNOWN") if isinstance(w, dict) else "UNKNOWN"
        page = _page_of(w) if isinstance(w, dict) else 0
        whole = IMAGE_CAP_WARNING in str(w.get("message") or "") if isinstance(w, dict) else True
        if paged and page >= 1 and not whole:
            mark(page, code)
        elif code not in doc:
            doc.append(code)
    px = image_px or {}
    places = image_places or {}
    blocks = [b for b in data.get("blocks") or [] if isinstance(b, dict)]
    shown: dict[str, set[int]] = {}
    for b in blocks:
        for name in _image_names(b):
            shown.setdefault(name, set()).add(int(b.get("pageNumber") or 1))
    page_total = int(data.get("pageCount") or 0) or len({int(b.get("pageNumber") or 1) for b in blocks})
    # a PDF page kordoc rendered and OCR'd whole (not only its uncovered regions): its pictures were read
    whole_ocr = {int(e.get("pageNumber") or 0) for e in data.get("ocrLines") or []
                 if isinstance(e, dict) and not e.get("regionsOnly")} if paged else set()

    def banded(name: str) -> bool:  # every use of it lies in a header or footer: its place is known
        uses = places.get(name) or []
        return bool(uses) and all(u.get("band") in ("header", "footer") for u in uses)

    def small(name: str) -> bool:
        size = px.get(name)
        if size is None or size[0] >= SMALL_IMAGE_PX or size[1] >= SMALL_IMAGE_PX:
            return False
        if ftype == "hwpx":  # every use shown small; any use of unknown size makes the size unknown
            uses = places.get(name) or []
            return bool(uses) and all(u.get("share") is not None and u["share"] < IMAGE_SHARE for u in uses)
        return True

    def repeated(name: str) -> bool:  # on every page of a document of several pages
        return page_total >= 2 and len(shown.get(name, ())) >= page_total

    decoration = sorted(n for n in shown if banded(n) and (small(n) or repeated(n)))
    for b in blocks:
        page = int(b.get("pageNumber") or 1)
        for name in _image_names(b):
            if (paged and page in whole_ocr) or name in decoration:
                continue
            mark(page, "IMAGE")
    return {"doc": doc, "pages": pages, **({"decoration": decoration} if decoration else {})}


_SIZE_TAG = re.compile(r"<(?:\w+:)?(sz|curSz|orgSz)\b([^>]*)>")
_WIDTH = re.compile(r'\bwidth="(-?\d+)"')
_HEIGHT = re.compile(r'\bheight="(-?\d+)"')
_REL_TO = re.compile(r'\b(?:width|height)RelTo="([^"]*)"')
_PIC = re.compile(r"<(?:\w+:)?pic\b.*?</(?:\w+:)?pic>", re.S)
_PIC_REF = re.compile(r'binaryItemIDRef="([^"]+)"')
_PAGE_PR = re.compile(r'<(?:\w+:)?pagePr\b[^>]*?\bwidth="(\d+)"[^>]*?\bheight="(\d+)"')
_ITEM = re.compile(r'<(?:\w+:)?item\b[^>]*>')


def hwpx_size(pic: str) -> tuple[int, int] | None:
    """The displayed size of an HWPX picture element in HWPUNIT, read as kordoc reads it: `hp:sz` first (when
    its size is absolute), then `hp:curSz`, then `hp:orgSz`; a size counts only when both values are positive and
    below 2**31 (Hancom writes `curSz` 0 x 0 for a picture shown at its original size). None when no size is usable:
    the picture's size is unknown and it counts."""
    tags: dict[str, str] = {}
    for m in _SIZE_TAG.finditer(pic or ""):
        tags.setdefault(m.group(1), m.group(2))
    for name in ("sz", "curSz", "orgSz"):
        attrs = tags.get(name)
        if attrs is None:
            continue
        if name == "sz" and any(r.upper() != "ABSOLUTE" for r in _REL_TO.findall(attrs)):
            continue  # a size relative to the paper or the column: not in HWPUNIT
        w, h = _WIDTH.search(attrs), _HEIGHT.search(attrs)
        if w and h and 0 < int(w.group(1)) < 2**31 and 0 < int(h.group(1)) < 2**31:
            return int(w.group(1)), int(h.group(1))
    return None


# a header or footer element with its content (a self-closing one holds nothing and never spans the body)
_HEADER_FOOTER = re.compile(r"<(?:\w+:)?(header|footer)\b[^>]*(?<!/)>.*?</(?:\w+:)?\1>", re.S)


def hwpx_image_places(path: str | Path, data: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """Every use of each picture of an HWPX file, by kordoc image name ({"image_001.png": [{"share": 0.012, "band":
    "header"}, …]}), one per `hp:pic` that references it: its displayed size (`hwpx_size`: `hp:sz`, `hp:curSz`,
    `hp:orgSz`, in HWPUNIT) against the page size of its section (`hp:pagePr`), None when either is unknown; and
    «header» or «footer» when the use lies inside a header or footer (`hp:header`, `hp:footer`), else None (in the
    body, its place on the page is not known). kordoc's `images` list names each image's package entry (`source`, e.g.
    «BinData/logo.png»), the manifest (`Contents/content.hpf`) maps that entry to the item id the pictures reference.
    Images not found this way are left out (unknown: they count). Any problem reading the package gives {}."""
    import zipfile

    try:
        with zipfile.ZipFile(path) as z:
            names = z.namelist()
            manifest = next((z.read(n).decode("utf-8", "replace") for n in names if n.lower().endswith("content.hpf")), "")
            sections = [z.read(n).decode("utf-8", "replace") for n in sorted(names)
                        if re.search(r"(?i)contents/section\d+\.xml$", n)]
    except (OSError, zipfile.BadZipFile, KeyError, ValueError, RuntimeError):
        return {}
    href_to_id: dict[str, str] = {}
    for tag in _ITEM.findall(manifest):
        i, h = re.search(r'\bid="([^"]+)"', tag), re.search(r'\bhref="([^"]+)"', tag)
        if i and h:
            href_to_id[h.group(1).lstrip("/").lower()] = i.group(1)
    by_id: dict[str, list[dict[str, Any]]] = {}
    for sec in sections:
        page = _PAGE_PR.search(sec)
        area = int(page.group(1)) * int(page.group(2)) if page else 0
        bands = [(m.start(), m.end(), m.group(1)) for m in _HEADER_FOOTER.finditer(sec)]
        for pm in _PIC.finditer(sec):
            ref = _PIC_REF.search(pm.group(0))
            if not ref:
                continue
            size = hwpx_size(pm.group(0))
            by_id.setdefault(ref.group(1), []).append({
                "share": size[0] * size[1] / area if (size and area) else None,
                "band": next((k for a, b, k in bands if a <= pm.start() < b), None)})
    out: dict[str, list[dict[str, Any]]] = {}
    for img in data.get("images") or []:
        if not isinstance(img, dict):
            continue
        src = str(img.get("source") or "").lstrip("/").lower()
        item = href_to_id.get(src)
        if item is not None and item in by_id and img.get("filename"):
            out[str(img["filename"])] = by_id[item]
    return out


def hwpx_image_shares(path: str | Path, data: dict[str, Any]) -> dict[str, float | None]:
    """Share of its page each picture of an HWPX file covers, by kordoc image name ({"image_001.png": 0.012}): its
    largest use (`hwpx_image_places`), None when any use has no usable size (reviewer A 4: an unknown use never
    inherits another use's small size). Images not found in the package are left out; a package that cannot be read
    gives {}."""
    out: dict[str, float | None] = {}
    for name, uses in hwpx_image_places(path, data).items():
        shares = [u["share"] for u in uses]
        out[name] = None if any(x is None for x in shares) else max(shares)
    return out


def pixel_size(head: bytes) -> tuple[int, int] | None:
    """(width, height) in pixels from the first bytes of a PNG, JPEG, GIF, BMP or WebP image; None for other formats
    (WMF, EMF, …) or a header that cannot be read."""
    import struct

    try:
        if head[:8] == b"\x89PNG\r\n\x1a\n" and head[12:16] == b"IHDR":
            return struct.unpack(">II", head[16:24])
        if head[:6] in (b"GIF87a", b"GIF89a"):
            return struct.unpack("<HH", head[6:10])
        if head[:2] == b"BM":
            w, h = struct.unpack("<ii", head[18:26])
            return abs(w), abs(h)
        if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
            kind = head[12:16]
            if kind == b"VP8X":
                return int.from_bytes(head[24:27], "little") + 1, int.from_bytes(head[27:30], "little") + 1
            if kind == b"VP8 ":
                w, h = struct.unpack("<HH", head[26:30])
                return w & 0x3FFF, h & 0x3FFF
            if kind == b"VP8L":
                bits = int.from_bytes(head[21:25], "little")
                return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
            return None
        if head[:2] == b"\xff\xd8":
            i = 2
            while i + 9 < len(head):
                if head[i] != 0xFF:
                    i += 1
                    continue
                marker = head[i + 1]
                if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7 or marker == 0xFF:
                    i += 1 if marker == 0xFF else 2
                    continue
                size = struct.unpack(">H", head[i + 2:i + 4])[0]
                if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                    h, w = struct.unpack(">HH", head[i + 5:i + 9])
                    return w, h
                i += 2 + size
    except (struct.error, IndexError, ValueError):
        return None
    return None


_PIXEL_HEAD = 262_144  # bytes read from an image to find its size (a JPEG's frame header may follow large metadata)


def image_pixels(data: dict[str, Any], image_dir: str | Path | None = None) -> dict[str, tuple[int, int]]:
    """Pixel size of each image kordoc extracted, by image name ({"image_001.png": (120, 80)}): from the base64 bytes
    in `images[].data`, or, when kordoc wrote references instead (`images[].path`, a large document), from the file
    in `image_dir` (its output folder). Images whose size cannot be read are left out (unknown: they count)."""
    import base64
    import binascii

    out: dict[str, tuple[int, int]] = {}
    for img in data.get("images") or []:
        if not isinstance(img, dict) or not img.get("filename"):
            continue
        head = b""
        raw = img.get("data")
        if isinstance(raw, str) and raw:
            chars = raw[:(_PIXEL_HEAD // 3 + 1) * 4]
            try:
                head = base64.b64decode(chars[:len(chars) // 4 * 4], validate=False)
            except (binascii.Error, ValueError):
                head = b""
        elif image_dir is not None and isinstance(img.get("path"), str):
            f = Path(image_dir) / img["path"]
            try:
                with open(f, "rb") as fh:
                    head = fh.read(_PIXEL_HEAD)
            except OSError:
                head = b""
        size = pixel_size(head) if head else None
        if size and size[0] > 0 and size[1] > 0:
            out[str(img["filename"])] = (int(size[0]), int(size[1]))
    return out


def _blank_pages(data: dict[str, Any], blocks: list[Block], page_count: int,
                 state: dict[str, Any] | None = None) -> list[int]:
    """Pages with nothing on them, recorded only on affirmative evidence of emptiness: no block of any kind (an
    image block counts even without text), no text, no image the engine read (kordoc's PDF page quality:
    `ocrApplied` marks a page whose image content was read; an `ocrLines` entry likewise), no reason kordoc gave
    for OCR other than «little text», and nothing that says the page might hold unread content (`unread_state`: a
    text-loss warning naming the page, or the document in doubt; a photo whose image kordoc skipped and whose OCR
    failed leaves exactly «no block, no text, no ocrApplied»). Missing or failed OCR stays uncertain. Unknown (no
    page quality, e.g. images or HWPX) means not blank. A truly blank page of a typed PDF has no warning (kordoc does
    not even try OCR there)."""
    quality = {int(q.get("page") or 0): q for q in data.get("pageQuality") or [] if isinstance(q, dict)}
    if not quality:
        return []
    state = state if state is not None else unread_state(data)
    if state["doc"]:
        return []
    unread = {int(p) for p in state["pages"]}
    used = {b.page for b in blocks}
    # image presence, whatever text came with it (an image block is content even when nothing was read from it)
    used |= {int(b.get("pageNumber") or 1) for b in data.get("blocks") or [] if b.get("type") == "image"}
    read = {int(p.get("pageNumber") or 0) for p in data.get("ocrLines") or []}
    # affirmative evidence of emptiness only: kordoc measured the page, found no text and nothing it wanted to OCR
    # (a page of glyphs drawn as paths, «vector_text», is content), read nothing by OCR, and reported nothing
    return [p for p in range(1, page_count + 1)
            if p in quality and p not in used and p not in read and p not in unread
            and not quality[p].get("ocrApplied") and not int(quality[p].get("textChars") or 0)
            and quality[p].get("ocrReason") in (None, "low_text")]


def parse_json(data: dict[str, Any], image_places: dict[str, list[dict[str, Any]]] | None = None,
               image_dir: str | Path | None = None) -> ParsedDoc:
    """A kordoc JSON result as a ParsedDoc. `image_places`: picture name -> its uses in an HWPX package
    (`hwpx_image_places`); `image_dir`: kordoc's output folder, for images it wrote as files instead of bytes
    (`image_pixels`)."""
    if not data.get("success", False):
        return ParsedDoc(ok=False, file_type=data.get("fileType", ""), page_count=0, blocks=[],
                         error=data.get("error") or "문서를 읽지 못했습니다.")
    blocks, unplaced = _blocks_from_json(data)
    pages = int(data.get("pageCount") or max([b.page for b in blocks] or [0]))
    state = unread_state(data, image_places, image_pixels(data, image_dir))
    return ParsedDoc(ok=True, file_type=data.get("fileType", ""), page_count=pages, blocks=blocks,
                     markdown=data.get("markdown", ""), blank_pages=_blank_pages(data, blocks, pages, state),
                     ocr_unplaced=unplaced, unread=state)


def parse_args(files: list[Path], outdir: Path) -> list[str]:
    """The kordoc command line the app parses with (JSON with OCR line boxes, one output per input in `outdir`).
    The OCR fixtures of the tests are made with the same call (tests/fixtures/kordoc_ocr, tools/make_ocr_fixtures.py)."""
    args = [*(str(f) for f in files), "--format", "json", "--ocr-lines", "-d", str(outdir)]
    if len(files) > 1:
        args += ["--jobs", "2"]
    return args


def parse(path: str | Path, timeout: int = 180) -> ParsedDoc:
    """Parse one document into page-numbered blocks."""
    return parse_many([path], timeout=timeout)[str(path)]


def parse_many(paths: list[str | Path], timeout: int = 600) -> dict[str, ParsedDoc]:
    """Parse several documents in one kordoc process (much faster than one call per file)."""
    result: dict[str, ParsedDoc] = {}
    todo = []
    for p in paths:
        if Path(p).suffix.lower() not in SUPPORTED_EXT:
            result[str(p)] = ParsedDoc(ok=False, file_type=Path(p).suffix.lower().lstrip("."), page_count=0,
                                       blocks=[], error="지원하지 않는 파일 형식입니다.")
        else:
            todo.append(Path(p))
    if not todo:
        return result
    with tempfile.TemporaryDirectory(prefix="da_kordoc_") as tmp:
        tmpdir = Path(tmp)
        # kordoc names outputs by input stem; copy inputs under unique stems to avoid clashes.
        staged: dict[Path, Path] = {}
        for i, p in enumerate(todo):
            dst = tmpdir / "in" / f"f{i:04d}{p.suffix.lower()}"
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(p, dst)
            staged[p] = dst
        outdir = tmpdir / "out"
        outdir.mkdir()
        args = parse_args(list(staged.values()), outdir)
        try:
            proc = run_cli(args, timeout=timeout)
        except subprocess.TimeoutExpired:
            proc = None
        for p, s in staged.items():
            out_json = outdir / f"{s.stem}.json"
            if out_json.exists():
                try:
                    data = json.loads(out_json.read_text(encoding="utf-8"))
                    places = hwpx_image_places(s, data) if str(data.get("fileType") or "") == "hwpx" else None
                    result[str(p)] = parse_json(data, places, outdir)
                    continue
                except (json.JSONDecodeError, OSError) as e:  # pragma: no cover - defensive
                    err = f"엔진 결과를 읽지 못했습니다: {e}"
            else:
                err = "문서를 읽지 못했습니다."
                if proc is None:
                    err = "문서 읽기 시간이 초과되었습니다. 파일이 너무 크거나 손상되었는지 확인하세요."
            result[str(p)] = ParsedDoc(ok=False, file_type=p.suffix.lower().lstrip("."), page_count=0, blocks=[],
                                       error=err)
    return result


def generate_hwpx(markdown: str, out_path: str | Path, preset: str = "보고서", extra: list[str] | None = None) -> Path:
    """Markdown -> HWPX via `kordoc generate`."""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="da_gen_") as tmp:
        md = Path(tmp) / "doc.md"
        md.write_text(markdown, encoding="utf-8")
        proc = run_cli(["generate", str(md), "--preset", preset, "-o", str(out_path), *(extra or [])])
    if proc.returncode != 0 or not out_path.exists():
        raise RuntimeError(f"HWPX 생성에 실패했습니다. {proc.stderr.strip()[-300:]}")
    return out_path


def render(path: str | Path, out_path: str | Path, fmt: str = "pdf", browser: str | None = None) -> Path:
    """HWPX/HWP -> pdf/png/svg via `kordoc render`. PDF needs puppeteer-core (vendor/kordoc) and a
    Chromium-family browser; `browser` is its executable (e.g. Edge), else kordoc auto-detects."""
    out_path = Path(out_path)
    extra = ["--browser", str(browser)] if browser else []
    proc = run_cli(["render", str(path), "--format", fmt, "-o", str(out_path), *extra], timeout=300)
    if proc.returncode != 0 or not out_path.exists():
        raise RuntimeError(f"문서 변환에 실패했습니다. {proc.stderr.strip()[-300:]}")
    return out_path


def compare(a: str | Path, b: str | Path) -> dict[str, Any]:
    """Block-level diff between two documents via `kordoc compare --json`."""
    proc = run_cli(["compare", str(a), str(b), "--json"], timeout=300)
    # exit code 1 means "differences found", which is a normal outcome
    if proc.returncode not in (0, 1):
        raise RuntimeError(f"문서 비교에 실패했습니다. {proc.stderr.strip()[-300:]}")
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError:
        return {"raw": proc.stdout}
