"""Code-decided check items (숫자·날짜·제출 여부는 코드가 먼저 판정).

Owner: stream S1. Each rule: `fn(ctx: CaseContext, item: dict) -> Judgment`.
Register with @rule("<rule id from criteria yaml>"). Unknown rule ids become 판단 유보
in judge.evaluate_item, so the table can list rules before they exist.

Verdict policy shared by every rule:
  - a required document is missing                       -> 보완 필요 (supplement)
  - two documents state different facts                  -> 불일치 (mismatch)
  - a stated fact falls short of the criterion           -> 보완 필요 (supplement)
  - the document is there but the value cannot be found  -> 판단 유보 (defer, reviewer looks)
Reasons are one Korean line naming the documents and values («계획서 120명 · 배치표 100명 기준»);
evidence points at the exact block of every document the reason mentions.

Scan guard (every rule, `scan_guard`): a definite verdict (충족·불일치·보완 필요) whose deciding value or text was
read from a scan or photo (OCR; for text inside a mostly typed block, the matched part's position decides,
`_block_ev`) becomes 판단 유보 «스캔에서 읽은 값으로 판정이 갈립니다. 원본과 대조해 판단하세요» followed by what
the machine read, with the scanned values in the evidence (marked `ocr`). Another typed copy of the same evidence
(same key and value in another document of the same type that identifies the same record, e.g. the same policy
number, judge.CaseContext.digital_copy) confirms the reading and clears the guard; the document the value is
compared with, the applicant's own claim, another record and lossy keys never do. A typed value that a scanned
reading of the same key and document type contradicts holds the item showing both; readings are compared as the
rules compare them (`reading`: spacing, punctuation and dash variants do not make a contradiction).

Insurance readings (C-02, C-03): when the insurance documents hold a typed and a scanned reading of the deciding
values, the typed one decides only if both come from the same record and agree; otherwise the item is 판단 유보
showing both readings (a typed value never silently wins over a disagreeing scan, and a typed certificate of
another policy never displaces the scanned one).

«Not found» (tri-state): a finding that rests on a value NOT being found — «… 없음», and 충족 where the other
document of a comparison gave no value — is held the same way when a document searched holds text read from a
scan or a page without any text (`_scanned_text` markers): «<finding> · <서류> 스캔·사진 부분 원문 확인». A page
counts as without text unless the engine recorded it as truly blank (no kordoc warning about it). Content
the engine saw but did not read, on a page with typed text or not, holds it too (`unread_state`, recorded at
parse, an earlier revision: «<finding> · <서류> 일부를 읽지 못함 · 원본 파일 확인»). A document the engine could not read at all is
unread, not empty: «<finding> · <서류> 파일을 읽지 못함 · 원본 파일 확인». A precondition (`applies_if`)
that says «does not apply» is held by judge.evaluate_item when a document it searched is also missing or may sit
inside a merged file (`absence_doubt`).
"""

from __future__ import annotations

import functools
import json
import math
import re
from datetime import date
from pathlib import Path
from typing import Any, Callable, Iterable

from . import extract, store
from .extract import parse_date_range, text_ocr
from .models import DOC_TYPE_LABELS, FIELD_KEYS, Evidence, FieldValue, Judgment, Verdict

RULES: dict[str, Callable[..., Judgment]] = {}
# Applicability checks for `applies_if:` in the criteria table: fn(ctx, item) -> bool.
PRECONDITIONS: dict[str, Callable[..., bool]] = {}
# The document types each precondition searches (a False answer is a «not found» over them).
PRECONDITION_SOURCES: dict[str, tuple[str, ...]] = {}

SCAN_REASON = "스캔에서 읽은 값으로 판정이 갈립니다. 원본과 대조해 판단하세요"


def rule(rule_id: str):
    def deco(fn: Callable[..., Judgment]) -> Callable[..., Judgment]:
        @functools.wraps(fn)
        def guarded(ctx: Any, item: dict[str, Any]) -> Judgment:
            return scan_guard(ctx, item, fn(ctx, item))

        RULES[rule_id] = guarded
        return guarded

    return deco


def precondition(cond_id: str, sources: tuple[str, ...] = ()):
    def deco(fn: Callable[..., bool]) -> Callable[..., bool]:
        PRECONDITIONS[cond_id] = fn
        if sources:
            PRECONDITION_SOURCES[cond_id] = sources
        return fn

    return deco


# ---- helpers -------------------------------------------------------------------

# short forms used inside reason sentences («계획서 180명 · 배치표 150명 기준»)
SHORT = {
    "plan": "계획서", "application": "신청서", "schedule": "일정표", "staffing": "배치표",
    "qualification": "이수 확인", "insurance": "보험 증빙", "safety": "안전 계획", "other": "기타 서류",
}
# full paper names: the labels of models.DOC_TYPE_LABELS (one copy)
DOC_NAME = {d.value: label for d, label in DOC_TYPE_LABELS.items() if d.value != "other"}
_ORDER = ("plan", "application", "schedule", "staffing", "insurance", "qualification", "safety", "other")


def _unique(evidence: Iterable[Evidence | None]) -> list[Evidence]:
    """One evidence entry per block (for display). Two entries for the same block keep the one marked OCR: a
    mostly typed block can hold the deciding text in its OCR part."""
    pos: dict[Any, int] = {}
    evs: list[Evidence] = []
    for e in evidence:
        if e is None:
            continue
        k = e.block_id or (e.doc_id, e.page, e.snippet)
        if k in pos:
            if e.ocr and not evs[pos[k]].ocr:
                evs[pos[k]] = e
            continue
        pos[k] = len(evs)
        evs.append(e)
    return evs


def _j(item: dict[str, Any], verdict: Verdict, reason: str, evidence: Iterable[Evidence | None] = (),
       decided_by: Iterable[FieldValue | Evidence | None] | None = None) -> Judgment:
    """`decided_by`: the values and text the verdict rests on, for the scan guard. Default: every piece of
    evidence the reason names (before de-duplication by block: a typed value and OCR-read text of the same block
    both decide). Rules pass it when the evidence also shows supporting values, when a deciding value is not
    shown, and for «not found» findings (the scanned text of the documents searched, `_scanned_text`)."""
    named = [e for e in evidence if e is not None]
    j = Judgment(item_id=item["id"], title=item["title"], verdict=verdict, method="rule", reason=reason,
                 evidence=_unique(named), area=item.get("area", ""), basis=item.get("basis", ""))
    j.decided_by = [x for x in (named if decided_by is None else decided_by) if x is not None]
    return j


def _ev(fv: FieldValue | None) -> Evidence | None:
    if fv is None:
        return None
    ev = Evidence(doc_id=fv.doc_id, filename=fv.filename or "", page=fv.page, snippet=fv.snippet,
                  block_id=fv.block_id, doc_type=fv.doc_type, score=fv.confidence, ocr=fv.ocr)
    ev._field = fv  # type: ignore[attr-defined]  # the value behind it, for the scan guard (not serialised)
    return ev


_DASHES = re.compile(r"[~∼〜～\-‐‑‒–—―−]")
_MIDDOTS = re.compile(r"[·ㆍ・‧∙]")


def reading(fv: FieldValue) -> str:
    """A value as the rules compare it (conservative): numbers and dates are already normalised by
    extraction; text folds only whitespace (removed), dash and tilde variants (written «~») and middle-dot variants
    (· ㆍ ・, written «·»): «광장 1 ~ 3구역» = «광장 1-3구역», «가상 시민문화회관» = «가상시민문화회관», «1ㆍ2구역» =
    «1·2구역». Nothing else is removed or folded: punctuation next to a digit or inside a name or identifier stays
    («제1.2교육관» ≠ «제12교육관»), and so does letter case."""
    v = fv.value or ""
    if fv.key in FIELD_KEYS and FIELD_KEYS[fv.key][1] in ("int", "date", "bool"):
        return v.strip()
    return _MIDDOTS.sub("·", _DASHES.sub("~", re.sub(r"\s+", "", v)))


# Separators between tokens of a text value; «.», «,» and «:» between two digits belong to the number (22:30, 0.8).
_TOKEN_SEP = re.compile(r"[\s·ㆍ・‧∙;/|()（）\[\]{}~∼〜～\-‐‑‒–—―−]|(?<!\d)[.,:]|[.,:](?!\d)")
# Text keys a document states once as a list or a section: a scanned part of the typed text agrees with it.
CONTAINED_KEYS = frozenset({"setup_plan", "night_programs", "staff_qualifications"})


def _tokens(text: str) -> list[str]:
    return [t for t in _TOKEN_SEP.split(text or "") if t]


def contained(part: str, whole: str) -> bool:
    """Whether `part` occurs in `whole` on token boundaries: its tokens (words and numbers, separators ignored)
    are a run of the tokens of `whole`, so no word and no number is split («22:3» is no part of «22:30», «시설
    무대» no part of «가상A시설 무대»)."""
    p, w = _tokens(part), _tokens(whole)
    return bool(p) and any(w[i:i + len(p)] == p for i in range(len(w) - len(p) + 1))


def _disagreeing_scan(ctx: Any, fv: FieldValue) -> FieldValue | None:
    """A reading of the same key in the same document type, read by OCR, that differs from the typed value `fv`
    (the typed value would otherwise win silently by its higher confidence). Readings are compared as the rules
    compare them (`reading`): a scan that differs only in spacing, dashes or middle dots agrees. For the text keys a
    document states once as a list or section (CONTAINED_KEYS: setup place, night programmes, qualifications), a
    scanned reading of the SAME document that is `contained` in the typed one agrees too (a scanned page
    repeating part of the typed list)."""
    if fv.ocr or not hasattr(ctx, "values"):
        return None
    mine = reading(fv)
    for o in ctx.values(fv.key, fv.doc_type):
        if not o.ocr or reading(o) == mine:
            continue
        if fv.key in CONTAINED_KEYS and o.doc_id == fv.doc_id and contained(o.value, fv.value):
            continue
        return o
    return None


def unread_why(markers: Iterable[Any]) -> str:
    """Why a «not found» over these documents needs a person (`_unread_markers`): «행사계획서 파일을 읽지 못함 · 원본
    파일 확인» for a file the engine could not read, «행사일정표 일부를 읽지 못함 · 원본 파일 확인» for content the
    engine saw but did not read, «행사일정표 스캔·사진 부분 원문 확인» for scanned text or a page without
    text, or several of these."""
    markers = list(markers)

    def names(kinds: tuple[str, ...]) -> list[str]:
        return list(dict.fromkeys(getattr(x, "_doc_name", "") or "서류" for x in markers
                                  if getattr(x, "_absence", "") in kinds))

    gone, partial, seen = names(("unreadable",)), names(("partial",)), names(("ocr", "blank"))
    parts = [f"{'·'.join(gone)} 파일을 읽지 못함"] if gone else []
    if partial:
        parts.append(f"{'·'.join(partial)} 일부를 읽지 못함")
    parts.append(f"{'·'.join(seen)} 스캔·사진 부분 원문 확인" if seen else "원본 파일 확인")
    return " · ".join(parts)


def scan_guard(ctx: Any, item: dict[str, Any], j: Judgment) -> Judgment:
    """Hold a definite verdict that rests on text read from a scan or photo, or on a value not being found in
    a document that holds such text or a page without text, or on a typed value that a scanned reading of the
    same key and document type contradicts (both readings shown; see the module docstring)."""
    if j.verdict is Verdict.DEFER:
        return j
    scanned: list[Evidence] = []
    unread: list[Evidence] = []
    confirmed: list[Evidence] = []
    for x in j.decided_by:
        if getattr(x, "_absence", None):  # a marker from _scanned_text: the searched text may be unread
            unread.append(x)
            continue
        fv = x if isinstance(x, FieldValue) else getattr(x, "_field", None)
        other = _disagreeing_scan(ctx, fv) if fv is not None else None
        if other is not None:  # a typed value and a scanned reading say different things: a person compares
            held = Judgment(item_id=j.item_id, title=j.title, verdict=Verdict.DEFER, method="rule",
                            reason=(f"{fv.label} 입력 값과 스캔 인식 값이 서로 다름 · 입력 {fv.raw} · 스캔 인식 {other.raw} "
                                    f"· 원본과 대조해 판단하세요"),
                            evidence=_unique([*j.evidence, _ev(fv), _ev(other)]), area=j.area, basis=j.basis,
                            guard="scan", absent=list(j.absent))
            held.decided_by = [*j.decided_by, other]
            return held
        if not (fv.ocr if fv is not None else getattr(x, "ocr", False)):
            continue
        copy = ctx.digital_copy(fv) if fv is not None and hasattr(ctx, "digital_copy") else None
        if copy is not None:  # another typed copy of the same evidence states the same value
            confirmed.append(_ev(copy))  # type: ignore[arg-type]
        else:
            scanned.append(_ev(fv) if fv is not None else x)  # type: ignore[arg-type]
    if confirmed:
        j.evidence = _unique([*j.evidence, *confirmed])
    if not scanned and not unread:
        return j
    if scanned:
        reason = f"{SCAN_REASON} · 스캔 인식 {j.reason}"
    else:
        reason = f"{j.reason} · {unread_why(unread)}"
    held = Judgment(item_id=j.item_id, title=j.title, verdict=Verdict.DEFER, method="rule", reason=reason,
                    evidence=_unique([*j.evidence, *scanned, *unread]), area=j.area, basis=j.basis, guard="scan",
                    absent=list(j.absent))
    held.decided_by = list(j.decided_by)
    return held


# Files whose page count is exact (a page without any text is an image the OCR could not read). HWP/HWPX page
# numbers depend on layout, so only pages that exist as blocks are looked at there.
_PAGED = {"pdf", "image", "jpg", "jpeg", "png", "tif", "tiff", "bmp", "gif", "webp"}
BLANK_SNIPPET = "(글자를 읽지 못한 쪽 · 스캔·사진)"
UNREADABLE_SNIPPET = "(파일을 읽지 못함 · 원본 파일 확인)"
UNPLACED_SNIPPET = "(스캔에서 읽은 글의 위치를 찾지 못한 쪽 · 원문 확인)"
PARTIAL_DOC_SNIPPET = "(문서 일부를 읽지 못함 · 원본 파일 확인)"
PARTIAL_PAGE_SNIPPET = "(이 쪽 일부를 읽지 못함 · 그림·누락 경고 · 원본 파일 확인)"


# Parse revision (pipeline.PARSE_REV) since which the unread state is recorded at parse.
UNREAD_STATE_REV = 5
READ_BEFORE = "READ_STATE_UNKNOWN"


def unread_state(d: dict[str, Any]) -> dict[str, Any]:
    """The unread state recorded at parse ({"doc": [codes], "pages": {"<page>": [codes]}, "decoration": [picture
    names]}, documents.unread_json, an earlier revision; the pictures kordoc_bridge found to be decoration since an earlier revision). A document
    the engine read before an earlier revision (parse revision 1 to 4; no revision, from an earlier revision and before, when it was read from a
    stored file) has an unknown state, which counts (J-6: «READ_STATE_UNKNOWN», a document marker) until it is
    read again (pipeline.reread_old_documents); a row made without a file and without a revision records its state."""
    rev = d.get("parse_rev")
    old = int(rev) < UNREAD_STATE_REV if rev else bool(d.get("stored_path"))
    if d.get("parse_ok") and old:
        return {"doc": [READ_BEFORE], "pages": {}, "decoration": []}
    try:
        st = json.loads(d.get("unread_json") or "{}")
    except (TypeError, ValueError):
        return {"doc": ["UNREADABLE_RECORD"], "pages": {}, "decoration": []}
    if not isinstance(st, dict):
        return {"doc": ["UNREADABLE_RECORD"], "pages": {}, "decoration": []}
    pages = st.get("pages") if isinstance(st.get("pages"), dict) else {}
    deco = st.get("decoration") if isinstance(st.get("decoration"), list) else []
    return {"doc": list(st.get("doc") or []), "pages": pages, "decoration": [x for x in deco if isinstance(x, str)]}


def has_unread_state(d: dict[str, Any]) -> bool:
    """Whether a document holds content the engine did not read: it could not be read at all, it carries a
    document or page unread marker (`unread_state`; read before an earlier revision, its state is unknown and counts), an OCR line
    placed in no block, or a page without any text. Text read by OCR is read."""
    return any(getattr(m, "_absence", "") in ("unreadable", "partial", "blank") or m.snippet == UNPLACED_SNIPPET
               for m in _unread_markers(d))


def unreadable(d: dict[str, Any]) -> bool:
    """A document row the engine could not read at all: `parse_ok` 0 (password, damage, an unsupported variant) or
    NULL (never read). A hand-built row without the column counts as read."""
    return "parse_ok" in d and not d["parse_ok"]


def _pages(d: dict[str, Any], column: str) -> set[int]:
    """A JSON page list recorded on the document at parse (blank_pages, ocr_unplaced); empty when unreadable."""
    try:
        return {int(p) for p in json.loads(d.get(column) or "[]")}
    except (TypeError, ValueError):
        return set()


def _blank_pages(d: dict[str, Any]) -> set[int]:
    """Pages the engine found empty (no block, no text, no image it read, and no kordoc warning that the page may
    hold unread content; recorded at parse). A record made before the warnings were read (parse revision below
    kordoc_bridge.BLANK_PAGES_REV) is not trusted: its pages count as unread until the document is read
    again (pipeline.reread_old_documents)."""
    from .kordoc_bridge import BLANK_PAGES_REV

    if int(d.get("parse_rev") or 0) < BLANK_PAGES_REV:
        return set()
    return _pages(d, "blank_pages")


def _blank_page(d: dict[str, Any], blocks: list[dict[str, Any]]) -> int | None:
    """First page of the document with no text at all (only images, or nothing the engine could read). A page
    recorded as empty (nothing on it at all, no warning about it) is not unread content; a document read before
    an earlier revision has no such record, so any page without text counts."""
    texted = {b["page"] for b in blocks if b.get("kind") != "image" and (b.get("text") or "").strip()}
    pages = {b["page"] for b in blocks}
    if (d.get("file_type") or "").lower() in _PAGED and d.get("page_count"):
        pages |= set(range(1, int(d["page_count"]) + 1))
    empty = _blank_pages(d) - {b["page"] for b in blocks}
    return next((p for p in sorted(pages) if p not in texted and p not in empty), None)


def _marker(d: dict[str, Any], name: str, kind: str, page: int, snippet: str, block_id: int | None = None) -> Evidence:
    ev = Evidence(doc_id=d["id"], filename=d.get("filename") or "", page=page, snippet=snippet, block_id=block_id,
                  doc_type=d.get("doc_type"), ocr=True)
    ev._absence, ev._doc_name = kind, name  # type: ignore[attr-defined]
    return ev


def _unread_markers(d: dict[str, Any]) -> list[Evidence]:
    """What a search over this document cannot rely on: its first text read from a scan (a block, or an OCR
    line inside a typed block), its first page holding an OCR line placed in no block (`ocr_unplaced`),
    the content the engine saw but did not read (`unread_state`, an earlier revision: a document-level text-loss warning, and the
    first page with a page-level one or with a picture that may hold text, typed text on the page or not) and its
    first page without any text; for a document the engine could not read at all (password, damage, an unsupported
    variant: `parse_ok` 0, no text and no pages) one marker «파일을 읽지 못함»: it is unread, not empty. Each marker
    is an Evidence marked `ocr` (so a decision on it carries the document's identity), carrying `_absence` («ocr» |
    «blank» | «partial» | «unreadable») and `_doc_name` for the reason."""
    name = DOC_NAME.get(d.get("doc_type") or "", d.get("filename") or "서류")
    if unreadable(d):
        return [_marker(d, name, "unreadable", 1, UNREADABLE_SNIPPET)]
    blocks = store.list_blocks(d["id"])
    out: list[Evidence] = []
    state = unread_state(d)
    if state["doc"]:
        out.append(_marker(d, name, "partial", 1, PARTIAL_DOC_SNIPPET))
    marked = sorted(int(p) for p in state["pages"] if str(p).isdigit())
    if marked:
        out.append(_marker(d, name, "partial", marked[0], PARTIAL_PAGE_SNIPPET))
    b = next((b for b in blocks if b.get("styled") in (0, False) and (b.get("text") or "").strip()), None)
    if b is None:
        b = next((b for b in blocks if b.get("ocr_spans") and (b.get("text") or "").strip()), None)
    if b is not None:
        ev = _block_ev(d, b)
        ev.ocr = True
        ev._absence, ev._doc_name = "ocr", name  # type: ignore[attr-defined]
        out.append(ev)
    lost = _pages(d, "ocr_unplaced")
    if lost:  # an OCR line on this page was placed in no block (kordoc_bridge._mark_ocr): unverified content
        ev = Evidence(doc_id=d["id"], filename=d.get("filename") or "", page=min(lost), snippet=UNPLACED_SNIPPET,
                      block_id=None, doc_type=d.get("doc_type"), ocr=True)
        ev._absence, ev._doc_name = "ocr", name  # type: ignore[attr-defined]
        out.append(ev)
    page = _blank_page(d, blocks)
    if page is not None:
        img = next((x for x in blocks if x["page"] == page), None)
        ev = Evidence(doc_id=d["id"], filename=d.get("filename") or "", page=page, snippet=BLANK_SNIPPET,
                      block_id=img["id"] if img else None, doc_type=d.get("doc_type"), ocr=True)
        ev._absence, ev._doc_name = "blank", name  # type: ignore[attr-defined]
        out.append(ev)
    return out


def _scanned_text(ctx: Any, doc_types: Iterable[str]) -> list[Evidence]:
    """For a «not found» finding over these document types: markers for the text that may hold what was not
    found (_unread_markers). Empty when those documents are typed text on every page (the absence then needs
    no person)."""
    out: list[Evidence] = []
    for dt in doc_types:
        for d in ctx.docs_of(dt):
            out.extend(_unread_markers(d))
    return out


def merged_evidence(ctx: Any, m: dict[str, Any]) -> Evidence | None:
    """The page of a merged file that seems to hold a missing document (classify.merged_parts entry)."""
    d = next((x for x in ctx.documents if x["id"] == m.get("doc_id")), None)
    if d is None:
        return None
    page = int(m.get("page") or 1)
    b = next((x for x in store.list_blocks(d["id"], page) if (x.get("text") or "").strip()), None)
    if b is None:
        return Evidence(doc_id=d["id"], filename=d["filename"], page=page, snippet="", doc_type=d.get("doc_type"))
    return _block_ev(d, b)


def absence_doubt(ctx: Any, doc_types: Iterable[str]) -> list[dict[str, Any]]:
    """Why «not found» over these document types cannot be trusted: [{doc_type, kind, why, evidence}] with kind
    missing (not submitted), merged (may sit inside a merged file), ocr (holds text read from a scan) or blank
    (a page without text). Empty when every document searched is there and typed throughout."""
    out: list[dict[str, Any]] = []
    for dt in doc_types:
        name = DOC_NAME.get(dt, dt)
        docs = ctx.docs_of(dt)
        if not docs:
            m = (getattr(ctx, "merged", None) or {}).get(dt)
            if m:
                out.append({"doc_type": dt, "kind": "merged", "evidence": merged_evidence(ctx, m),
                            "why": f"{name} 합본 파일 {m['filename']} {m['page']}쪽에 있을 수 있음"})
            else:
                out.append({"doc_type": dt, "kind": "missing", "evidence": None, "why": f"{name} 없음"})
            continue
        for d in docs:
            for ev in _unread_markers(d):
                kind = ev._absence  # type: ignore[attr-defined]
                if kind == "ocr":
                    why = f"{name} 스캔·사진 부분 있음"
                elif kind == "unreadable":
                    why = f"{name} 파일을 읽지 못함"
                elif kind == "partial":
                    why = (f"{name} {ev.page}쪽 일부를 읽지 못함" if ev.snippet == PARTIAL_PAGE_SNIPPET
                           else f"{name} 일부를 읽지 못함")
                else:
                    why = f"{name} {ev.page}쪽 글자 없음(스캔·사진)"
                out.append({"doc_type": dt, "kind": kind, "evidence": ev, "why": why})
    return out


def doubt_judgment(item: dict[str, Any], doubt: list[dict[str, Any]], prefix: str) -> Judgment:
    """판단 유보 «<prefix> · <why>» for a precondition that could not be settled (absence_doubt)."""
    kinds = {d["kind"] for d in doubt}
    guard = "scan" if kinds & {"ocr", "blank", "unreadable", "partial"} else ("missing" if "missing" in kinds else "merged")
    whys = list(dict.fromkeys(d["why"] for d in doubt))
    j = _j(item, Verdict.DEFER, f"{prefix} · {' · '.join(whys[:3])}",
           [d["evidence"] for d in doubt if d["evidence"] is not None])
    j.guard = guard
    j.absent = [d["doc_type"] for d in doubt if d["kind"] in ("missing", "merged")]
    return j


def _first(ctx: Any, key: str, doc_types: Iterable[str] = _ORDER) -> FieldValue | None:
    for dt in doc_types:
        v = ctx.value(key, dt)
        if v is not None:
            return v
    return None


def _by_doc(ctx: Any, key: str, doc_types: Iterable[str]) -> list[FieldValue]:
    """Best value per document type, in the given order."""
    return [v for v in (ctx.value(key, dt) for dt in doc_types) if v is not None]


def _int(fv: FieldValue | None) -> int | None:
    try:
        return int(fv.value) if fv is not None else None
    except ValueError:
        return None


def _src(fv: FieldValue) -> str:
    return SHORT.get(fv.doc_type or "other", "서류")


def _missing(item: dict[str, Any], *doc_types: str) -> Judgment:
    names = "·".join(DOC_NAME.get(d, d) for d in doc_types)
    j = _j(item, Verdict.SUPPLEMENT, f"{names} 없음 · 제출 필요")
    j.absent = list(doc_types)  # an absence finding: no page to cite; a merged file may hold it (judge)
    return j


def _defer(item: dict[str, Any], what: str, evidence: Iterable[Evidence | None] = ()) -> Judgment:
    return _j(item, Verdict.DEFER, f"{what} · 담당자 확인", evidence)


def _md(iso: str) -> str:
    d = date.fromisoformat(iso)
    return f"{d.month}. {d.day}."


def _range(a: str, b: str) -> str:
    if a == b:
        return _md(a)
    da, db = date.fromisoformat(a), date.fromisoformat(b)
    if (da.year, da.month) == (db.year, db.month):
        return f"{_md(a)}~{db.day}."
    return f"{_md(a)}~{_md(b)}"


def _money(n: int) -> str:
    eok, rest = divmod(n, 10**8)
    man = rest // 10**4
    parts = []
    if eok:
        parts.append(f"{eok}억")
    if man:
        parts.append(f"{man // 1000}천만" if man % 1000 == 0 and man >= 1000 else f"{man:,}만")
    if not parts:
        return f"{n:,}원"
    return " ".join(parts) + " 원"


def _blocks(ctx: Any, doc_types: Iterable[str], typed_first: bool = False) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """(document, block) pairs in document order; `typed_first` puts blocks read from a scan last, so a search
    that stops at the first match prefers the typed copy of a text."""
    out = []
    for dt in doc_types:
        for d in ctx.docs_of(dt):
            out.extend((d, b) for b in store.list_blocks(d["id"]))
    if typed_first:
        out.sort(key=lambda db: db[1].get("styled") in (0, False))  # stable: order kept within each group
    return out


def _block_ev(doc: dict[str, Any], b: dict[str, Any], needle: str = "",
              span: tuple[int, int] | None = None) -> Evidence:
    """Evidence for a block. `span` (character range of the matched text) or `needle` (the matched text) says
    which part decides: the evidence is marked OCR when that part was read by OCR, even inside a mostly typed
    block (extract.text_ocr, span-level provenance); with neither, any OCR part of the block counts."""
    text = b["text"] or ""
    snippet = text
    if "\n" in text:
        lines = [ln for ln in text.split("\n") if needle and needle in ln]
        snippet = lines[0] if lines else text.split("\n")[0]
    return Evidence(doc_id=doc["id"], filename=doc["filename"], page=b["page"] or 1, snippet=snippet[:120],
                    block_id=b["id"], doc_type=doc["doc_type"], score=None,
                    ocr=text_ocr(b, needle or None, span))


def _nospace(s: str) -> str:
    return re.sub(r"\s+", "", s or "")


# ---- A-02 ----------------------------------------------------------------------

@rule("program_units_listed")
def program_units_listed(ctx: Any, item: dict[str, Any]) -> Judgment:
    if not ctx.has_doc("plan"):
        return _missing(item, "plan")
    units = ctx.value("program_units", "plan")
    if units is None or (_int(units) or 0) == 0:
        return _j(item, Verdict.SUPPLEMENT, "행사계획서에 세부 프로그램 목록 없음 · 보완 필요",
                  decided_by=[units, *_scanned_text(ctx, ["plan"])])
    names = [n.strip() for n in units.raw.split(" · ") if n.strip()]
    if not ctx.has_doc("schedule"):  # decided by the missing document, not by the list
        j = _j(item, Verdict.SUPPLEMENT, f"계획서 세부 프로그램 {len(names)}개 · 행사일정표 없음", [_ev(units)],
               decided_by=[])
        j.absent = ["schedule"]
        return j
    sched = _blocks(ctx, ["schedule"], typed_first=True)
    hits: dict[str, tuple[dict, dict]] = {}
    for n in names:
        for d, b in sched:  # a typed occurrence wins over one read by OCR
            if _nospace(n) in _nospace(b["text"]):
                if n not in hits or (text_ocr(hits[n][1], n) and not text_ocr(b, n)):
                    hits[n] = (d, b)
                if not text_ocr(b, n):
                    break
    missing = [n for n in names if n not in hits]
    first_hit = next(iter(hits.values()), None)
    sched_ev = _block_ev(first_hit[0], first_hit[1], names[0]) if first_hit else None
    if missing:
        shown = ", ".join(missing[:2]) + (f" 외 {len(missing) - 2}개" if len(missing) > 2 else "")
        return _j(item, Verdict.SUPPLEMENT, f"일정표에 없는 세부 프로그램 {len(missing)}개 · {shown}",
                  [_ev(units), sched_ev], decided_by=[units, *_scanned_text(ctx, ["schedule"])])
    return _j(item, Verdict.MET, f"계획서 세부 프로그램 {len(names)}개 · 일정표에 모두 반영", [_ev(units), sched_ev],
              decided_by=[units, *(_block_ev(d, b, n) for n, (d, b) in hits.items())])


# ---- A-03 ----------------------------------------------------------------------

_DAY_RE = re.compile(r"(\d+)\s*일차\s*(20\d{2}\s*[./-]\s*\d{1,2}\s*[./-]\s*\d{1,2}\.?)")


@rule("schedule_matches_plan")
def schedule_matches_plan(ctx: Any, item: dict[str, Any]) -> Judgment:
    # the item compares the schedule with the plan: both are required documents
    absent = [d for d in ("plan", "schedule") if not ctx.has_doc(d)]
    if absent:
        return _missing(item, *absent)
    ps, pe = _first(ctx, "period_start", ["plan", "application"]), _first(ctx, "period_end", ["plan", "application"])
    if ps is None or pe is None:
        return _defer(item, "계획서 행사 기간을 찾지 못함")
    plan_range = (ps.value, pe.value)
    # the application must state the same period as the plan
    ap_s, ap_e = ctx.value("period_start", "application"), ctx.value("period_end", "application")
    if ps.doc_type == "plan" and ap_s and ap_e and (ap_s.value, ap_e.value) != plan_range:
        return _j(item, Verdict.MISMATCH,
                  f"계획서 {_range(*plan_range)} · 신청서 {_range(ap_s.value, ap_e.value)}", [_ev(ps), _ev(ap_s)],
                  decided_by=[ps, pe, ap_s, ap_e])
    ss, se = ctx.value("period_start", "schedule"), ctx.value("period_end", "schedule")
    evs: list[Evidence | None] = [_ev(ps), _ev(ss)]
    # day lines «1일차 2026. 10. 14.» must fall inside the plan period
    days: list[tuple[str, dict, dict, tuple[int, int]]] = []
    for d, b in _blocks(ctx, ["schedule"]):
        for m in _DAY_RE.finditer(b["text"] or ""):
            r = parse_date_range(m.group(2))
            if r:
                days.append((r[0], d, b, m.span()))
    # every day line read decides «inside the period»; its own characters decide whether it was read by OCR
    day_evs = [_block_ev(d, b, span=sp) for _, d, b, sp in days]
    if ss is None or se is None:
        if not days:
            return _defer(item, "일정표에서 행사 날짜를 찾지 못함", [_ev(ps)])
        sched_range = (min(x[0] for x in days), max(x[0] for x in days))
        evs.append(day_evs[0])
        decided: list[FieldValue | Evidence | None] = [ps, pe, *day_evs]
    else:
        sched_range = (ss.value, se.value)
        decided = [ps, pe, ss, se]
    outside = [(x, ev) for x, ev in zip(days, day_evs) if not (plan_range[0] <= x[0] <= plan_range[1])]
    if sched_range != plan_range:
        return _j(item, Verdict.MISMATCH, f"계획서 {_range(*plan_range)} · 일정표 {_range(*sched_range)}", evs,
                  decided_by=decided)
    if outside:
        x, ev = outside[0]
        return _j(item, Verdict.MISMATCH, f"계획서 {_range(*plan_range)} · 일정표 {_md(x[0])} 일정 포함",
                  evs + [ev], decided_by=[*decided, ev])
    # agreement also rests on the documents that stated no period (the plan, or the application, unread there)
    silent = ([] if ps.doc_type == "plan" else ["plan"]) + ([] if (ap_s and ap_e) else ["application"])
    return _j(item, Verdict.MET, f"계획서·일정표 모두 {_range(*plan_range)}", evs,
              decided_by=[*decided, *day_evs, *_scanned_text(ctx, silent)])


def _silent(vals: list[FieldValue], doc_types: tuple[str, ...]) -> list[str]:
    """The document types of a comparison that gave no value: agreement (충족) rests on their silence, which
    is only a finding when their text was read (scan_guard holds it otherwise)."""
    have = {v.doc_type for v in vals}
    return [d for d in doc_types if d not in have]


# ---- B-01 ----------------------------------------------------------------------

@rule("staff_qualifications_listed")
def staff_qualifications_listed(ctx: Any, item: dict[str, Any]) -> Judgment:
    if not ctx.has_doc("staffing") and not ctx.has_doc("qualification"):
        return _missing(item, "staffing", "qualification")
    q = _first(ctx, "staff_qualifications", ["staffing", "qualification", "plan"])
    if q is None:
        return _j(item, Verdict.SUPPLEMENT, "배치표에 운영요원 이수 교육 기재 없음 · 이수 확인 필요",
                  decided_by=_scanned_text(ctx, ["staffing", "qualification", "plan"]))
    kinds = [k for k in q.value.split(" · ") if k]
    staff = _int(_first(ctx, "staff_count", ["staffing", "plan"]))
    qcert = ctx.value("staff_qualifications", "qualification")
    who = f"{_src(q)} 운영요원 {staff}명" if staff and q.doc_type == "staffing" else _src(q)
    head = kinds[0] + (f" 외 {len(kinds) - 1}종" if len(kinds) > 1 else "")
    extra = " · 이수 확인 제출" if qcert is not None and q.doc_type != "qualification" else ""
    # the certificate's own list only supports the finding (it is there); the listed qualifications decide
    return _j(item, Verdict.MET, f"{who} 이수 교육 기재({head}){extra}", [_ev(q), _ev(qcert)], decided_by=[q])


# ---- B-02 ----------------------------------------------------------------------

@rule("staffing_matches_participants")
def staffing_matches_participants(ctx: Any, item: dict[str, Any]) -> Judgment:
    ratio = int((item.get("params") or {}).get("participants_per_staff", 50))
    if not ctx.has_doc("staffing"):
        return _missing(item, "staffing")
    parts = _by_doc(ctx, "participants", ["plan", "application"])
    if not parts:
        if not ctx.has_doc("plan") and not ctx.has_doc("application"):
            return _missing(item, "plan")
        return _defer(item, "참가 인원을 찾지 못함")
    p = parts[0]
    pn = _int(p)
    other = next((x for x in parts[1:] if _int(x) != pn), None)
    if other is not None:
        return _j(item, Verdict.MISMATCH, f"{_src(p)} {pn}명 · {_src(other)} {_int(other)}명", [_ev(p), _ev(other)])
    basis = ctx.value("staffing_basis", "staffing")
    staff = ctx.value("staff_count", "staffing") or ctx.value("staff_count", "plan")
    if basis is not None and _int(basis) != pn:
        return _j(item, Verdict.MISMATCH, f"{_src(p)} {pn}명 · 배치표 {_int(basis)}명 기준", [_ev(p), _ev(basis)])
    if staff is None or _int(staff) is None or pn is None:
        return _defer(item, "배치표에서 운영요원 수를 찾지 못함", [_ev(p), _ev(basis)])
    need = max(1, math.ceil(pn / ratio))
    ln = _int(staff)
    if ln < need:
        return _j(item, Verdict.SUPPLEMENT, f"{_src(p)} {pn}명 · 운영요원 {ln}명 · 기준 {need}명 이상 필요",
                  [_ev(p), _ev(staff)])
    basis_txt = f" · 배치표 {_int(basis)}명 기준" if basis is not None else ""
    # 충족 also rests on what was NOT found: a staffing basis, and a second participant count
    silent = _silent(parts, ("plan", "application")) + (["staffing"] if basis is None else [])
    return _j(item, Verdict.MET, f"{_src(p)} {pn}명{basis_txt} · 운영요원 {ln}명(기준 {need}명 이상)",
              [_ev(p), _ev(basis), _ev(staff)], decided_by=[p, basis, staff, *_scanned_text(ctx, silent)])


# ---- B-03 ----------------------------------------------------------------------

@rule("safety_staff_present")
def safety_staff_present(ctx: Any, item: dict[str, Any]) -> Judgment:
    if not ctx.has_doc("staffing") and not ctx.has_doc("plan"):
        return _missing(item, "staffing")
    s = _first(ctx, "safety_staff_count", ["staffing", "plan", "safety"])
    if s is None:
        return _j(item, Verdict.SUPPLEMENT, "배치표·계획서에 안전관리 인력 기재 없음",
                  decided_by=_scanned_text(ctx, ["staffing", "plan", "safety"]))
    n = _int(s) or 0
    if n < 1:
        return _j(item, Verdict.SUPPLEMENT, f"{_src(s)} 안전요원 0명 · 안전관리 인력 확보 필요", [_ev(s)])
    return _j(item, Verdict.MET, f"{_src(s)} 안전요원 {n}명", [_ev(s)])


# ---- C-01 ----------------------------------------------------------------------

@rule("venue_stated")
def venue_stated(ctx: Any, item: dict[str, Any]) -> Judgment:
    vals = _by_doc(ctx, "venue", ["plan", "application"])
    if not vals:
        if not ctx.has_doc("plan") and not ctx.has_doc("application"):
            return _missing(item, "plan")
        return _j(item, Verdict.SUPPLEMENT, "계획서·신청서에 행사 장소 기재 없음",
                  decided_by=_scanned_text(ctx, ["plan", "application"]))
    if len({_nospace(v.value) for v in vals}) > 1:
        return _j(item, Verdict.MISMATCH, " · ".join(f"{_src(v)} {v.value}" for v in vals), [_ev(v) for v in vals])
    where = "·".join(_src(v) for v in vals)
    agree = " 일치" if len(vals) > 1 else ""
    return _j(item, Verdict.MET, f"행사 장소 {vals[0].value} · {where}{agree}", [_ev(v) for v in vals],
              decided_by=[*vals, *_scanned_text(ctx, _silent(vals, ("plan", "application")))])


# ---- insurance readings (C-02, C-03) ---------------------------------------------

def _insurance_conflict(ctx: Any, item: dict[str, Any], keys: tuple[str, ...], what: str,
                        show: Callable[[dict[str, FieldValue]], str]) -> Judgment | None:
    """A typed and a scanned reading of the deciding insurance values. The typed one decides (None) only when
    every scanned reading comes from the same record (judge.CaseContext.same_record) and agrees with it;
    otherwise 판단 유보 (guard «scan») showing both readings: a disagreement, or a typed certificate that may be
    another policy than the scanned one."""
    typed = {k: [v for v in ctx.values(k, "insurance") if not v.ocr] for k in keys}
    scans = {k: [v for v in ctx.values(k, "insurance") if v.ocr] for k in keys}
    if not any(typed.values()) or not any(scans.values()):
        return None
    best_t = {k: typed[k][0] for k in keys if typed[k]}
    best_s = {k: scans[k][0] for k in keys if scans[k]}
    scanned = [v for k in keys for v in scans[k]]
    same = getattr(ctx, "same_record", None)
    linked = all(any(v.doc_id == t.doc_id or (same is not None and same(v.doc_id, t.doc_id, "insurance"))
                     for t in best_t.values()) for v in scanned)
    agree = all(v.value == best_t[k].value for k in keys if k in best_t for v in scans[k])
    if linked and agree:
        return None
    if not agree:
        reason = f"보험 증빙 {what}이 서로 다름 · 입력 {show(best_t)} · 스캔 인식 {show(best_s)} · 원본과 대조해 판단하세요"
    else:
        tn = Path(next(iter(best_t.values())).filename or "서류").stem
        sn = Path(scanned[0].filename or "서류").stem
        reason = (f"보험 증빙 여러 건 · 입력 {show(best_t)}({tn}) · 스캔 인식 {show(best_s)}({sn}) · "
                  f"같은 증권인지 원본과 대조해 판단하세요")
    values = [*best_t.values(), *scanned]
    j = _j(item, Verdict.DEFER, reason, [_ev(v) for v in values], decided_by=values)
    j.guard = "scan"
    return j


def _show_period(vals: dict[str, FieldValue]) -> str:
    s, e = vals.get("insurance_start"), vals.get("insurance_end")
    if s and e:
        return _range(s.value, e.value)
    return f"{_md(s.value)}~" if s else (f"~{_md(e.value)}" if e else "")


# ---- C-02 ----------------------------------------------------------------------

@rule("insurance_covers_period")
def insurance_covers_period(ctx: Any, item: dict[str, Any]) -> Judgment:
    if not ctx.has_doc("insurance"):
        return _missing(item, "insurance")
    joined = ctx.value("insurance_joined", "insurance")
    if joined is not None and joined.value == "false":
        return _j(item, Verdict.SUPPLEMENT, "보험 미가입 기재 · 가입 증명 필요", [_ev(joined)])
    held = _insurance_conflict(ctx, item, ("insurance_start", "insurance_end"), "보장 기간", _show_period)
    if held is not None:
        return held
    ins_s, ins_e = ctx.value("insurance_start", "insurance"), ctx.value("insurance_end", "insurance")
    ps = _first(ctx, "period_start", ["plan", "application", "schedule"])
    pe = _first(ctx, "period_end", ["plan", "application", "schedule"])
    if ps is None or pe is None:
        return _defer(item, "행사 기간을 찾지 못함", [_ev(ins_e)])
    if ins_s is None or ins_e is None:
        return _defer(item, "보험 증빙에서 보장 기간을 찾지 못함", [_ev(ps)])
    act = _range(ps.value, pe.value)
    evs = [_ev(ins_e), _ev(ps)]
    decided = [ins_s, ins_e, ps, pe]
    if ins_s.value <= ps.value and ins_e.value >= pe.value:
        return _j(item, Verdict.MET, f"보장 기간 {_range(ins_s.value, ins_e.value)} · 행사일 {act} 포함", evs,
                  decided_by=decided)
    if ins_s.value <= ps.value:
        cover = f"~{_md(ins_e.value)}"
    elif ins_e.value >= pe.value:
        cover = f"{_md(ins_s.value)}~"
    else:
        cover = _range(ins_s.value, ins_e.value)
    return _j(item, Verdict.SUPPLEMENT, f"보장 기간 {cover} · 행사일 {act} 미포함", evs, decided_by=decided)


# ---- C-03 ----------------------------------------------------------------------

@rule("insurance_amount_ok")
def insurance_amount_ok(ctx: Any, item: dict[str, Any]) -> Judgment:
    minimum = int((item.get("params") or {}).get("min_person_limit", 100_000_000))
    if not ctx.has_doc("insurance"):
        return _missing(item, "insurance")
    held = _insurance_conflict(ctx, item, ("insurance_person_limit",), "대인 1인당 금액",
                               lambda v: _money(_int(v["insurance_person_limit"]) or 0))
    if held is not None:
        return held
    amt = ctx.value("insurance_person_limit", "insurance")
    if amt is None or _int(amt) is None:
        return _defer(item, "보험 증빙에서 대인 보장 금액을 찾지 못함")
    n = _int(amt)
    if n >= minimum:
        return _j(item, Verdict.MET, f"대인 1인당 {_money(n)} · 기준 {_money(minimum)} 이상", [_ev(amt)])
    return _j(item, Verdict.SUPPLEMENT, f"대인 1인당 {_money(n)} · 기준 {_money(minimum)} 미달", [_ev(amt)])


# ---- D-01 ----------------------------------------------------------------------

@rule("setup_plan_stated")
def setup_plan_stated(ctx: Any, item: dict[str, Any]) -> Judgment:
    if not ctx.has_doc("plan"):
        return _missing(item, "plan")
    lp = ctx.value("setup_plan", "plan")
    if lp is None:
        return _j(item, Verdict.SUPPLEMENT, "행사계획서에 설치 관리 계획 없음", decided_by=_scanned_text(ctx, ["plan"]))
    first = lp.value.split(" / ")[0]
    first = re.sub(r"^(?:설치\s*위치|임시\s*시설물)\s*[:：]\s*", "", first)
    if len(first) > 28:
        first = first[:28] + "…"
    return _j(item, Verdict.MET, f"계획서 설치 관리 기재 · {first}", [_ev(lp)])


# ---- D-02 ----------------------------------------------------------------------

# An office consultation counts as answered only from a WHOLE recognised answer in an unambiguous place (the
# default is inverted; everything that is not plainly yes or plainly no is 판단 유보).
#
# Label: an office-consultation act («구청장 승인», «구청 측과 협의», «구청장 동의», …; `_ACT_RE`, with up to two
# words between the office and the act noun, J-3: «구청장 사전 승인 여부: 미승인» is a statement, so a «no» beside a
# «yes» holds the item; only the modifiers «사전», «최종» and «공식» let it decide, `_BOUND_ACT`: with any other word
# there a yes or no answer is other wording), then what forms put after it (`_LABEL_TAIL`): a parenthesis right after
# the act (part of the label: «구청 협의(구청장 승인)»), an optional done word and field suffix («완료 여부», «승인일»,
# «협의 일자», «확인란», «결과»), another parenthesis, then a colon or the end of the line. (K-1) a
# parenthesis there that holds anything but another act is read (`_aside`): an answer value or a mark in it
# («구청 협의(미완료)», «구청장 승인 여부(□ 예 ■ 아니오)») makes the statement doubt whatever else answers it, and other
# words in it («(확인)») make an unanswered label doubt instead of «label». Any other words after the act make the line
# a sentence, not a label («구청장 승인 및 … 협의 완료», «구청 협의 미완료 시 조치: …»): other wording, unless it is a
# completion sentence of an allowed shape (J-1 below).
# Place of the answer:
#   - after the colon, to the end of the line, together with the lines of the same text that continue it (a next line
#     continues the answer unless it opens a new item: a bullet or number, a «label:», another consultation). What
#     follows a non-empty answer may qualify it (`_held`): a next line or block led by «-», «※» or «단» or
#     indented further, and a following block that continues it (reviewer A 2: by position the blocks to its right on the
#     same line and the nearest block below in the section, else the next block); (K-2 c) every following
#     line or block but a «label:» line or a section title holds it, a bulleted or numbered one too («* 구청장 최종 결재는
#     행사 전», «1) 최종 결재: 미완료»), with that block in the evidence (its OCR shown); a blank line inside a block still
#     ends the answer;
#   - in a table, the answer cell paired with the label by a confirmed layout (`_paired_cells`, an earlier revision J-2): a row
#     layout (the label's row holds answer values: the cell to the right, valid only when every cell after it is empty
#     and the row below opens a new item or is empty), a column layout (a header row without answer values over rows
#     with them: the cells below, down to the next header, valid only when nothing else stands in their rows), an
#     option row («예 | 아니오», «완료 | 미완료»: read only by box marks in its cells or one tick in the row below under
#     one option) or a check matrix (option headers over the label's row: one tick under one option); any text in a
#     remarks («비고») row or column holds every consultation answer of the table; otherwise the place is ambiguous.
#     Since an earlier revision: a «label: answer» cell is held by a non-blank line after its answer in the cell or a non-empty row
#     below that is no «label:» row (K-2 a); a lone tick paired by row is read only under a yes-token header or with
#     no header above it, and an empty cell right of the label beside a tick elsewhere in the row is ambiguous (K-4:
#     «점검 항목 | 적합 | 부적합», «구분 | N | Y»). Since an earlier revision: a check matrix is read only under its own header, the
#     nearest row above holding more than marks (A-1, `_mark_row`), and a field about the act in the row below or a
#     cell to the right («승인 여부: 미승인», «결재: 미완료»; `_act_field`) holds the answer (A-2);
#   - an EMPTY answer stays empty: the next line, the next block (no positions), the block to the right on the same
#     line within ANSWER_GAP_PT or the block on the immediately next line (positions) count only when the WHOLE
#     candidate is an answer token, a tick list or (for a «…일/일자» label) a date; a second block to the right on the
#     same line makes the place ambiguous (J-2); a candidate that is no answer value and opens no new item may be the
#     answer in other words (other wording); a section title never takes one.
# Kind of an answer (`answer_kind`):
#   yes      the whole answer, spaces, punctuation and brackets trimmed, is one affirmative token (YES_TOKENS), or
#            exactly one ticked box on an affirmative option, or one full date under a «…일/일자» label on or before
#            the reference date (`reference_date`, an earlier revision J-4: the earlier of the document's own date, read only from a
#            whole «작성일», «신청일» or «제출일» label, also «…일자», K-3, the application's and the day the
#            bundle was received);
#   no       the whole answer is one negative token (NO_TOKENS), or exactly one ticked box on a negative option;
#   label    no answer: nothing, a placeholder («-», «(미기재)»), boxes with nothing ticked (only when no
#            mark the reader does not count may be the tick: «(X)» and «●» beside an option, or a tick without an
#            option, «■», make it doubt, K-1);
#   doubt    marks the reader does not know, several ticks or a tick on another option, a date in the future or
#            without a year or without a reference date, an ambiguous place;
#   unclear  any other wording: plans and conditions («9월 중 완료», «승인 후 시행», «완료할 계획»), «아직 …», mixed
#            words, long or wrapped answers, a sentence without a colon (except a completion sentence, J-1 below), and
#            (K-1) every body block of a section whose title names the act that yields no statement
#            («7. 구청 협의» / «□ 미완료», «□ 승인 대기»: `_body_statement`).
# Item: 충족 when every answered statement (not «label») is yes; 보완 필요 when every one is no; otherwise 판단 유보
# «구청 협의 답을 확정하지 못함 · 원문 확인». The evidence covers the label and the whole answer (cells, lines and
# blocks included), so OCR anywhere in it holds the item (scan guard).
_ACT_RE = re.compile(r"(?:구청\s*장|구청(?:\s*측)?)\s*(?:과|와)?\s*(?:의)?\s*"
                     r"(?:(?!승인|협의|동의)[가-힣]+\s*){0,2}(?:승인|협의|동의)")
# the acts whose answer decides (J-3): the office word, then at most the modifiers «사전», «최종», «공식»
_BOUND_ACT = re.compile(r"(?:구청\s*장|구청(?:\s*측)?)\s*(?:과|와)?\s*(?:의)?\s*(?:(?:사전|최종|공식)\s*){0,2}"
                        r"(?:승인|협의|동의)")
# a consultation named without the office («… 배치 협의 완료»): a statement in other words, never a label
_MENTION_RE = re.compile(r"협의\s*완료")
_PAREN = r"[ \t]*[(（\[][^()（）\[\]\n]{0,24}[)）\]]"
_LABEL_TAIL = re.compile(
    rf"(?P<p1>{_PAREN})?"
    r"(?:[ \t]*(?:완료|승인|동의|협의))?"
    r"(?:[ \t]*(?P<suffix>여부|일자|일(?![가-힣])|확인[ \t]*란|란(?![가-힣])|결과))?"
    rf"(?P<p2>{_PAREN})?"
    r"[ \t]*(?P<colon>[:：])?")
# K-1: marks the mark reader does not count as a tick but that may be one: a letter in brackets («(X)»,
# «[Y]»), and the personal-data mask «●» right beside an option word («○ 예 ● 아니오»)
_HIDDEN_TICK = re.compile(r"[(\[（]\s*[A-Za-z×✗✘]\s*[)\]）]|●\s*[가-힣]|[가-힣]\s*●")
# a line that opens a new item (it never continues the answer above it)
_LINE_LEAD = re.compile(r"^\s*(?:[□ㅇ○•·*▶■◦\-–※☞▷►◆◇]|[가-하A-Za-z][.)]|\(?\d{1,2}[.)])")
_FIELD_START = re.compile(r"^\s*[^\s:：|][^:：|]{0,24}[:：]")
ANSWER_GAP_PT = 150.0   # a block to the right on the same line answers an empty label only this close (PDF points)

YES_TOKENS = frozenset({"완료", "완료함", "승인", "승인함", "득", "예", "동의", "동의함", "적합", "협의함", "협의완료",
                        "승인완료", "확인함", "o", "○", "◯"})
NO_TOKENS = frozenset({"미완료", "미승인", "미협의", "미동의", "아니오", "아니요", "x", "×", "✗", "✘", "없음", "안함",
                       "부동의"})
_PLACEHOLDER = frozenset({"-", "–", "—", "미기재", "미작성", "미입력", "기재없음", "빈칸", "na", "n/a"})
_EDGE = " \t\r\n.,;:·ㆍ・‧∙!?'\"“”‘’()（）[]{}<>「」『』【】〈〉《》-–—~*※"
# marks the reader does not know: symbol-font glyphs (private use) and Latin-1 letters a symbol font draws as boxes
_ODD_MARK = re.compile("[-¢-¶¸-ÖØ-ÿ]")
_CONSULT_OPTION = re.compile(r"[가-힣]+")
_FULL_DATE = re.compile(r"^\s*(20\d{2})\s*(?:[./-]|년)\s*(\d{1,2})\s*(?:[./-]|월)\s*(\d{1,2})\s*(?:일|\.)?"
                        r"\s*(?:[(（][월화수목금토일][)）])?\s*\.?\s*$")
_SHORT_DATE = re.compile(r"^\s*(\d{1,2})\s*(?:[./-]|월)\s*(\d{1,2})\s*(?:일|\.)?\s*(?:[(（][월화수목금토일][)）])?\s*\.?\s*$")
_HEADER_WORDS = {"구분", "항목", "내용", "비고", "여부", "확인", "결과", "일자", "기타", "현황", "사항", "점검항목"}
_LABEL_END = re.compile(r"(?:여부|일자|결과|확인\s*란|현황|구분|항목|사항)\s*[:：]?\s*$|[:：]\s*$")
# J-2: the option words of an option row or a check matrix (the answer tokens that are words), and the marks that tick
# one of them from a cell of their own («○» under «아니오»); «X» and «●» (the personal-data mask) are no tick
_OPTION_WORDS = frozenset(t for t in YES_TOKENS | NO_TOKENS if re.fullmatch(r"[가-힣]+", t))
_TICK_CELL = frozenset({"○", "◯", "o", "v", "✓", "✔", "√", "■", "☑", "◉"})
_REMARK = "비고"


def _core(answer: str) -> str:
    """An answer as compared with the tokens: no spaces, edge punctuation and brackets trimmed, Latin lower case."""
    return re.sub(r"\s+", "", answer or "").strip(_EDGE).lower()


def _whole_date(answer: str) -> tuple[bool, date | None]:
    """(the whole answer is a date, that date when it is complete): «2026. 9. 1.», «2026-09-01», «2026년 9월 1일
    (화)» give (True, date); a date without a year (True, None); anything else (False, None)."""
    m = _FULL_DATE.match(answer or "")
    if m:
        try:
            return True, date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return True, None
    return bool(_SHORT_DATE.match(answer or "")), None


def answer_kind(answer: str, date_label: bool = False, ref: date | None = None) -> str:
    """The kind of a consultation answer (see the comment above): «yes», «no», «label» (no answer), «doubt» or
    «unclear». `date_label`: the label is a «…일/일자» field; `ref`: the date a date answer must not be after."""
    a = (answer or "").strip()
    if not a or re.sub(r"[\s()（）\[\]]", "", a).lower() in _PLACEHOLDER:
        return "label"
    core = _core(a)
    if not core:
        return "label"
    if core in YES_TOKENS:
        return "yes"
    if core in NO_TOKENS:
        return "no"
    if _ODD_MARK.search(a):
        return "doubt"
    if extract.has_marks(a):
        state, labels = extract.read_marks(a, _CONSULT_OPTION)
        if state == "none":
            # boxes, nothing ticked: the field was not answered, unless a mark the reader does not count may be the
            # tick (« 예 (X) 아니오», «○ 예 ● 아니오») or a tick stands without an option («■»): answered (K-1)
            return "doubt" if _HIDDEN_TICK.search(a) or _ticked_mark(a) else "label"
        if state != "ticked" or len(labels) != 1:
            return "doubt"
        k = _core(labels[0])
        return "yes" if k in YES_TOKENS else "no" if k in NO_TOKENS else "doubt"
    if date_label:
        whole, d = _whole_date(a)
        if whole:
            return "yes" if (d is not None and ref is not None and d <= ref) else "doubt"
    return "unclear"


def _ticked_mark(a: str) -> bool:
    """Whether a text holds a box mark the mark reader counts as ticked («■», «☑», «(V)», …)."""
    return any(extract._ticked(m) for m in extract._MARK.finditer(a or ""))  # noqa: SLF001


def _tick_list(a: str) -> bool:
    """Whether a text with box marks is a tick list of answer options («□ 예 □ 아니오», « 완료 (V) 미완료», «■»):
    every part between its marks is empty or an answer token. A box-bulleted line of other words («□ 참가자 확정»,
    «■ 야외형 □ 거리형») is a new item, not an answer."""
    return extract.has_marks(a) and all(not _core(p) or _core(p) in YES_TOKENS or _core(p) in NO_TOKENS
                                        for p in extract._MARK.sub("\x00", a).split("\x00"))  # noqa: SLF001


def _answer_value(text: str, date_label: bool = False) -> bool:
    """Whether a candidate is an answer value on its own: a placeholder, a whole token, a tick list of answer options
    or (for a date field) a whole date. Only such a candidate may answer an empty label from another line, block or
    cell."""
    a = (text or "").strip()
    if not a:
        return False
    if re.sub(r"[\s()（）\[\]]", "", a).lower() in _PLACEHOLDER:
        return True
    core = _core(a)
    return (core in YES_TOKENS or core in NO_TOKENS or _tick_list(a) or bool(_ODD_MARK.search(a))
            or (date_label and _whole_date(a)[0]))


def _new_item(line: str) -> bool:
    """Whether a line opens a new item: a bullet or number, a «label:», or a consultation of its own."""
    return bool(_LINE_LEAD.match(line or "") or _FIELD_START.match(line or "") or _ACT_RE.search(line or "")
                or _MENTION_RE.search(line or ""))


class Statement:
    """One consultation statement: its kind, the text shown in a reason (label and answer), and the evidence of
    every block part it was read from (label, answer cells, lines and blocks)."""

    def __init__(self, kind: str, said: str, evs: list[Evidence]):
        self.kind, self.said, self.evs = kind, said, evs

    @property
    def ocr(self) -> bool:
        return any(e.ocr for e in self.evs)


class _Read:
    """A label read in one text (a block, or one table cell at an offset): its kind, the shown text, the character
    spans of label and answer, whether it is a «…일/일자» field, whether it is an empty label at the very end of the
    text (`open`: the next cell or block may hold its answer), and what a parenthesis swallowed into the label holds
    (`aside`, K-1: None, «answer» or «words», see `_aside`)."""

    def __init__(self, kind: str, said: str, spans: list[tuple[int, int]], date_label: bool, open_: bool,
                 bound: bool = True, aside: str | None = None):
        self.kind, self.said, self.spans, self.date, self.open, self.bound = kind, said, spans, date_label, open_, bound
        self.aside = aside

    def decided(self, kind: str) -> str:
        """`kind` as this statement may give it: an act with another word between the office and the act noun than
        «사전», «최종» or «공식» never decides (J-3): its yes or no is other wording; an answer in a parenthesis of the
        label («구청 협의(미완료) 여부: 예», «구청장 승인 여부(□ 예 ■ 아니오)») is an answer too, so the statement is
        doubt whatever else answers it (K-1)."""
        if self.aside == "answer" and kind in ("yes", "no", "label"):
            return "doubt"
        return "unclear" if not self.bound and kind in ("yes", "no") else kind

    def settled(self, kind: str) -> str:
        """The kind once nothing else answers the label (K-1): an unanswered label whose parenthesis holds anything
        but another act («구청장 승인(확인) 여부:») is doubt, not «label»: the parenthesis may be its answer."""
        return "doubt" if kind == "label" and self.aside else kind


def _aside(t: re.Match) -> str | None:
    """What the parentheses `_LABEL_TAIL` swallowed into a label hold (K-1): None for nothing or another act
    («구청 협의(구청장 승인) 여부»: part of the label); «answer» for an answer value or a mark («(미완료)», «(미승인)»,
    «(□ 예 ■ 아니오)», «(X)», «(V)»); «words» for anything else («(확인)», «(결재)»)."""
    out = None
    for g in ("p1", "p2"):
        p = (t.group(g) or "").strip()
        inner = p[1:-1].strip()
        if not inner or _ACT_RE.fullmatch(inner):
            continue
        if _answer_value(inner) or extract.has_marks(p) or _HIDDEN_TICK.search(p) or _ODD_MARK.search(inner):
            return "answer"
        out = "words"
    return out


def _said(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _line_end(text: str, pos: int) -> int:
    e = text.find("\n", pos)
    return len(text) if e < 0 else e


def _continued(text: str, end: int) -> int:
    """Where an answer that reaches `end` (the end of a line) ends: the following lines continue it until a blank
    line or a line that opens a new item (`_new_item`)."""
    while end < len(text):
        s = end + 1
        e = _line_end(text, s)
        line = text[s:e]
        if not line.strip() or _new_item(line):
            break
        end = e
    return end


def _text_reads(text: str, base: int = 0, ref: date | None = None) -> list[_Read]:
    """Each consultation label of a text with its answer (see the comment above), and each consultation named in
    other words; offsets shifted by `base` (a table cell inside its block). An act with a word between the office
    and the act noun other than «사전», «최종» or «공식» is found but never decides (J-3): its yes or no is other
    wording."""
    out: list[_Read] = []
    taken = 0
    covered: list[tuple[int, int]] = []
    for m in _ACT_RE.finditer(text):
        if m.start() < taken:  # inside the label of the statement before («구청 협의(구청장 승인) 여부:»)
            continue
        bound = bool(_BOUND_ACT.fullmatch(m.group(0)))
        t = _LABEL_TAIL.match(text, m.end())
        aside = _aside(t)
        le = t.end()
        taken = le
        date_label = re.sub(r"\s+", "", t.group("suffix") or "") in ("일", "일자")
        line_end = _line_end(text, m.start())
        rest = text[le:line_end]
        if rest.strip():
            end = _continued(text, line_end)
            # after the colon: the answer; without a colon: a sentence (other wording)
            kind = answer_kind(text[le:end], date_label, ref) if t.group("colon") else "unclear"
            r = _Read(kind, _said(text[m.start():end]), [(base + m.start(), base + end)], date_label, False, bound,
                      aside)
            r.kind = r.decided(kind)
            out.append(r)
            covered.append((m.start(), end))
            continue
        if line_end >= len(text):  # an empty label at the very end: the next cell or block may answer it
            out.append(_Read("label", _said(text[m.start():line_end]).rstrip(":：").strip(),
                             [(base + m.start(), base + line_end)], date_label, True, bound, aside))
            covered.append((m.start(), line_end))
            continue
        s = line_end + 1  # an empty label: only a WHOLE answer value on the next line counts
        e = _line_end(text, s)
        cand_end = _continued(text, e)
        cand = text[s:cand_end]
        if _answer_value(cand, date_label):
            kind, end = answer_kind(cand, date_label, ref), cand_end
        elif not cand.strip() or _new_item(text[s:e]):
            kind, end = "label", line_end
        else:
            kind, end = "unclear", cand_end
        r = _Read(kind, _said(text[m.start():end]), [(base + m.start(), base + end)], date_label, False, bound, aside)
        r.kind = r.decided(kind)
        out.append(r)
        covered.append((m.start(), end))
    # a consultation named without the office, outside every statement above: other wording
    for m in _MENTION_RE.finditer(text):
        if any(a <= m.start() < b for a, b in covered):
            continue
        s = text.rfind("\n", 0, m.start()) + 1
        e = _line_end(text, m.end())
        # «협의 완료» alone is an answer value (of a label elsewhere), no statement; one leading bullet aside (a
        # «□»-bulleted line «□ 현장 책임자 배치 협의 완료» is other wording, not a tick list)
        if _answer_value(_ONE_LEAD.sub("", text[s:e], count=1)):
            continue
        out.append(_Read("unclear", _said(text[s:e]), [(base + s, base + e)], False, False))
        covered.append((s, e))
    return out


def _grid(b: dict[str, Any]) -> list[list[tuple[str, int]]] | None:
    """The cells of a table block as (stripped text, offset in the block text): from kordoc's cells when they rebuild
    the block text, else from text whose cells are joined by « | » (kordoc_bridge._table_text)."""
    text = b.get("text") or ""
    table = b.get("table")
    rows: list[list[tuple[str, int]]] = []
    if table:
        pos = 0
        rebuilt = []
        for r in table:
            row = []
            for ci, c in enumerate(r):
                s = (c or "").strip()
                row.append((s, pos))
                pos += len(s) + (3 if ci < len(r) - 1 else 0)
            pos += 1
            rows.append(row)
            rebuilt.append(" | ".join(s for s, _ in row))
        if "\n".join(rebuilt) == text:
            return rows
        rows = []
    if " | " not in text:
        return None
    pos = 0
    for line in text.split("\n"):
        row, col = [], 0
        for part in line.split(" | "):
            row.append((part.strip(), pos + col + (len(part) - len(part.lstrip()))))
            col += len(part) + 3
        rows.append(row)
        pos += len(line) + 1
    return rows


def _cell_kind(cell: str) -> str:
    """empty | answer (an answer value: token, tick list, date, placeholder) | label (a field label, a header word, a
    consultation label without answer) | text (anything else)."""
    s = (cell or "").strip()
    if not s:
        return "empty"
    if _answer_value(s, date_label=True):
        return "answer"
    reads = _text_reads(s)
    if (reads and all(r.open for r in reads)) or re.sub(r"\s+", "", s) in _HEADER_WORDS \
            or extract.is_field_label(s) or _LABEL_END.search(s):
        return "label"
    return "text"


def _option(cell: str) -> bool:
    return _core(cell) in _OPTION_WORDS


def _tick(cell: str) -> bool:
    return _core(cell) in _TICK_CELL


def _remarks(rows: list[list[tuple[str, int]]]) -> bool:
    """Whether a remarks («비고») row or column of the table holds any text (J-2: it may qualify every answer)."""
    for r, row in enumerate(rows):
        for c, (cell, _) in enumerate(row):
            if _core(cell) != _REMARK:
                continue
            below = (rows[rr][c][0] for rr in range(r + 1, len(rows)) if c < len(rows[rr]))
            if any(x for x, _ in row[c + 1:]) or any(below):
                return True
    return False


def _only(row: list[tuple[str, int]], keep: set[int]) -> bool:
    """Whether every cell of a row outside the columns `keep` is empty."""
    return all(not x for i, (x, _) in enumerate(row) if i not in keep)


# A-2: a field label about the act itself — its noun «승인», «협의», «동의» or «결재», after at most one bullet, a
# office word («구청장», «구청») and the modifiers of J-1 («승인 여부», «협의 결과», «최종 결재», «구청장 결재»,
# «최종 승인일»); «입주민 동의 여부» names another item (as before)
_ACT_FIELD = re.compile(r"^\s*(?:(?:구청\s*장|구청)\s*(?:의\s*)?)?(?:(?:사전|최종|공식)\s*){0,2}(?:승인|협의|동의|결재)")


def _act_field(text: str) -> bool:
    """Whether a table cell is a field about the act that is no consultation statement of its own (A-2: «승인 여부:
    미승인», «결재: 미완료»): below or beside an answer it holds that answer instead of being passed over as another
    labelled row. A consultation statement of its own («구청장 승인: 미승인») is read on its own, as before."""
    t = text or ""
    return bool(_ACT_FIELD.match(_ONE_LEAD.sub("", t, count=1))) and not (_ACT_RE.search(t) or _MENTION_RE.search(t))


def _row_below(rows: list[list[tuple[str, int]]], r: int, c: int) -> list[tuple[str, int]]:
    """The cells of row r + 1 when they continue or qualify row r (J-2): that row holds text and its cell in the
    label's column is no label (empty, a note, words) or, a field about the act (A-2: «승인 여부 |
    미승인» under «구청장 승인 | 완료»); [] when it is empty, absent or another labelled row."""
    if r + 1 >= len(rows) or not any(x for x, _ in rows[r + 1]):
        return []
    head = rows[r + 1][c][0] if c < len(rows[r + 1]) else ""
    return [] if _cell_kind(head) == "label" and not _act_field(head) else [x for x in rows[r + 1] if x[0]]


def _mark_row(row: list[tuple[str, int]], c: int) -> bool:
    """Whether a row holds nothing right of column c but marks (ticks, «X», a dash) or nothing: an answer row of a
    check matrix, never its header (A-1)."""
    return all(not _core(x) or _tick(x) or _core(x) in ("x", "×", "✗", "✘") for k, (x, _) in enumerate(row) if k > c)


def _option_cells(rows: list[list[tuple[str, int]]], r: int, c: int) -> tuple[str, list[tuple[str, int]]] | None:
    """An option row or a check matrix around the empty label cell (r, c) (J-2): (kind, the cells read), or None
    when there is neither.
      check matrix  the nearest row above holds two or more option words right of the label («점검 항목 | 미완료 |
                    완료») and no consultation: the label's row is read by exactly one tick («○», «V», «✓», «■» …) under
                    one option, with nothing else after the label; no tick at all is no answer («label»);
      option row    two or more option words after the label («구청 협의 여부 | 예 | 아니오»): box marks in the cells
                    are read as one tick list (every non-empty cell after the label must carry one); without marks only
                    one tick alone in the row below («| | ○»), under one option, chooses.
    Anything else (no tick, several, a tick beside the options in their own row, a mark that is no tick, other words,
    a note in the row below) is doubt. (A-1) the matrix's header is the nearest row above that holds more
    than marks (`_mark_row`): when that row is no recognised header («점검 항목 | 미이행 | 이행») while a recognised one
    stands further up («점검 항목 | 완료 | 미완료»), the place is ambiguous."""
    row = rows[r]
    after = [(k, x, o) for k, (x, o) in enumerate(row) if k > c and x]
    cells = [(x, o) for _, x, o in after]
    between: list[tuple[str, int]] = []    # the nearest row above that holds more than marks, when no header (A-1)
    for rh in range(r - 1, -1, -1):
        head = rows[rh]
        cols = [k for k in range(c + 1, len(head)) if _option(head[k][0])]
        if len(cols) < 2 or any(_ACT_RE.search(x) for x, _ in head):
            if not between and not _mark_row(head, c):
                between = [x for x in head if x[0]]
            continue
        if between:                            # another header stands between the answer and this one (A-1)
            return "doubt", cells + between
        ticked = [k for k, x, _ in after if _tick(x)]
        if any(k not in cols for k, _, _ in after) or len(ticked) != len(after) or len(ticked) > 1:
            return "doubt", cells          # words not under an option, several ticks, a mark that is no tick
        if not ticked:
            return "label", []
        below = _row_below(rows, r, c)
        return ("doubt", cells + below) if below else (answer_kind(head[ticked[0]][0]), cells + [head[ticked[0]]])
    joined = " ".join(x for _, x, _ in after)
    if len([w for w in _CONSULT_OPTION.findall(joined) if w in _OPTION_WORDS]) < 2:
        return None
    below = _row_below(rows, r, c)
    if any(extract.has_marks(x) for _, x, _ in after):
        if not all(extract.has_marks(x) for _, x, _ in after) or below:
            return "doubt", cells + below
        return answer_kind(joined), cells
    if any(not _option(x) for _, x, _ in after) or not below:
        return "doubt", cells + below      # words beside the options, a tick in their row, no mark row below
    marks = [k for k, (x, _) in enumerate(rows[r + 1]) if x]
    if len(marks) != 1 or marks[0] not in [k for k, _, _ in after] or not _tick(rows[r + 1][marks[0]][0]) \
            or _row_below(rows, r + 1, c):
        return "doubt", cells + below
    return answer_kind(row[marks[0]][0]), cells + [rows[r + 1][marks[0]]]


def _header_above(rows: list[list[tuple[str, int]]], r: int, k: int) -> tuple[str, int] | None:
    """The nearest non-empty cell above row r in column k that is no tick (the header a tick stands under), or None
    when there is none (K-4)."""
    for rr in range(r - 1, -1, -1):
        if k < len(rows[rr]) and rows[rr][k][0] and not _tick(rows[rr][k][0]):
            return rows[rr][k]
    return None


def _paired_cells(rows: list[list[tuple[str, int]]], r: int, c: int) -> tuple[str, list[tuple[str, int]]]:
    """The answer cells of the empty label cell (r, c) by a confirmed layout (J-2): («row», [the cell to the right])
    when that cell is an answer value, the cell below is none, every cell after it in the row is empty and the row
    below is empty or opens another labelled row; («column», the cells below down to the next label) when the
    label's row holds no answer value, the row below does, and each of those rows holds nothing but its answer;
    («ambiguous», cells) when a layout is not confirmed or something stands beside the answer; («none», []) when
    nothing answers it. Option rows and check matrices: `_option_cells`, called first. (K-4, check
    matrices whose headers are no answer tokens, «점검 항목 | 적합 | 부적합»): a lone tick paired by row is read only
    when the header above it (the nearest non-empty cell above that is no tick) is a yes token or there is none, and
    an empty or missing cell to the right of the label beside a tick elsewhere in the row is ambiguous."""
    row = rows[r]
    right = row[c + 1] if c + 1 < len(row) else None
    below = rows[r + 1][c] if r + 1 < len(rows) and c < len(rows[r + 1]) else None
    rk = _cell_kind(right[0]) if right is not None else "none"
    bk = _cell_kind(below[0]) if below is not None else "none"
    row_answers = any(_cell_kind(x) == "answer" for i, (x, _) in enumerate(row) if i != c)
    next_answers = r + 1 < len(rows) and any(_cell_kind(x) == "answer" for x, _ in rows[r + 1])

    def column() -> tuple[str, list[tuple[str, int]]]:
        cells = []
        for rr in range(r + 1, len(rows)):
            if c >= len(rows[rr]):
                continue
            if _cell_kind(rows[rr][c][0]) == "label":  # the next header: another part of the table
                break
            if not _only(rows[rr], {c}):      # something stands beside the answer (J-2)
                return "ambiguous", [*cells, *(x for x in rows[rr] if x[0])]
            cells.append(rows[rr][c])
        return "column", cells

    def by_row() -> tuple[str, list[tuple[str, int]]]:
        after = [x for x in row[c + 2:] if x[0]]
        if after:                              # every cell after the answer must be empty (J-2)
            return "ambiguous", [right, *after]
        below_row = _row_below(rows, r, c)     # a note or a continuation row, not another labelled row
        if below_row:
            return "ambiguous", [right, *below_row]
        head = _header_above(rows, r, c + 1)   # K-4: a tick under a header that is no yes token («미이행», «N»)
        if _tick(right[0]) and head is not None and _core(head[0]) not in YES_TOKENS:
            return "ambiguous", [head, right]
        return "row", [right]

    if rk == "answer":
        return ("ambiguous", [right, below]) if bk == "answer" else by_row()
    if rk == "text":
        if not row_answers and next_answers:   # a header row: the words to the right are another header
            return column()
        if bk in ("none", "empty", "label"):
            return by_row()
        return "ambiguous", [right, below]
    # nothing, an empty cell or a label to the right
    ticks = [x for k, x in enumerate(row) if k not in (c, c + 1) and x[0] and _tick(x[0])]
    if rk in ("none", "empty") and ticks:      # K-4: a tick elsewhere in the row, none beside the label
        return "ambiguous", ticks
    if bk == "answer":
        return column() if not row_answers else ("ambiguous", [below])
    if bk in ("empty", "text") and not row_answers and next_answers:
        return column()
    return "none", []


def _row_note(rows: list[list[tuple[str, int]]], r: int, c: int) -> list[tuple[str, int]]:
    """The cells of the row below row r when they may qualify a «label: answer» cell (r, c) (K-2 a): the row holds text
    and is no «label:» row: its cell in column c (or, when that is empty, its first non-empty cell) is no «label:
    value» and no label cell, or (A-2) a field about the act («승인 여부: 미승인»); [] otherwise."""
    if r + 1 >= len(rows):
        return []
    cells = [x for x in rows[r + 1] if x[0]]
    if not cells:
        return []
    head = rows[r + 1][c][0] if c < len(rows[r + 1]) and rows[r + 1][c][0] else cells[0][0]
    if (_FIELD_START.match(_ONE_LEAD.sub("", head, count=1)) or _cell_kind(head) == "label") and not _act_field(head):
        return []
    return cells


def _grid_reads(rows: list[list[tuple[str, int]]], ref: date | None) -> list[_Read]:
    """Statements of a table: each consultation cell read as text; an empty label cell takes its answer from an
    option row or check matrix (`_option_cells`) or the cell(s) its layout pairs it with (`_paired_cells`). The spans
    cover the label cell and every answer cell. Text in a remarks row or column makes every yes or no of the table
    doubt (J-2), and so do words after a «label: answer» cell that are not another «label: answer», a non-blank line
    after the answer in its own cell, and a non-empty row below it that is no «label:» row (K-2 a)."""
    out = []
    remarks = _remarks(rows)

    def held(kind: str) -> str:
        return "doubt" if remarks and kind in ("yes", "no") else kind

    for r, row in enumerate(rows):
        for c, (cell, off) in enumerate(row):
            if not (_ACT_RE.search(cell) or _MENTION_RE.search(cell)):
                continue
            for st in _text_reads(cell, off, ref):
                if not st.open:
                    kind = st.kind
                    if kind in ("yes", "no"):          # a «label:» cell to the right holds only about the act (A-2)
                        after = [x for x in row[c + 1:] if x[0] and (not _FIELD_START.match(x[0]) or _act_field(x[0]))]
                        below = _row_note(rows, r, c)
                        if after or cell[st.spans[0][1] - off:].strip() or below:
                            kind = "doubt"
                            said = " ".join([st.said, *(x for x, _ in after + below)])
                            out.append(_Read(kind, said, [*st.spans, *((o, o + len(x)) for x, o in after + below)],
                                             st.date, False))
                            continue
                    out.append(_Read(held(st.settled(kind)), st.said, st.spans, st.date, False))
                    continue
                opt = _option_cells(rows, r, c)
                if opt is not None:
                    kind, cells = opt
                    said = " ".join([st.said, *(x for x, _ in cells)])
                    out.append(_Read(held(st.settled(st.decided(kind))), said,
                                     [*st.spans, *((o, o + len(x)) for x, o in cells)], st.date, False))
                    continue
                how, cells = _paired_cells(rows, r, c)
                if how == "none" or not cells:
                    out.append(_Read(st.settled("label"), st.said, st.spans, st.date, False))
                elif how == "ambiguous":
                    cells = [x for x in cells if x is not None]
                    said = " ".join([st.said, *(x for x, _ in cells)])
                    out.append(_Read("doubt", said, [*st.spans, *((o, o + len(x)) for x, o in cells)], st.date, False))
                else:
                    for ans, aoff in cells:
                        kind = st.settled(st.decided(answer_kind(ans, st.date, ref)))
                        out.append(_Read(held(kind), f"{st.said} {ans}".strip(), [*st.spans, (aoff, aoff + len(ans))],
                                         st.date, False))
    return out


def _spans_ev(doc: dict[str, Any], b: dict[str, Any], spans: list[tuple[int, int]], snippet: str) -> Evidence:
    """Evidence for parts of a block: marked OCR when any part was read by OCR (extract.text_ocr)."""
    return Evidence(doc_id=doc["id"], filename=doc["filename"], page=b["page"] or 1, snippet=(snippet or "")[:120],
                    block_id=b["id"], doc_type=doc["doc_type"], score=None,
                    ocr=any(text_ocr(b, None, s) for s in spans))


def _box(b: dict[str, Any]) -> tuple[float, float, float, float] | None:
    bb = b.get("bbox") or {}
    if "x" not in bb or "y" not in bb:
        return None
    x0, y0 = float(bb["x"]), float(bb["y"])
    return x0, y0, x0 + float(bb.get("width") or 0), y0 + float(bb.get("height") or 0)


def _texted(x: dict[str, Any]) -> bool:
    return x.get("kind") != "image" and bool((x.get("text") or "").strip())


def _answer_blocks(blocks: list[dict[str, Any]], i: int) -> tuple[list[dict[str, Any]], bool]:
    """(the blocks that may answer an empty label ending block i, whether its place is ambiguous): by position the
    nearest block to its right on the same line within ANSWER_GAP_PT and the block on the immediately next line below
    it (horizontally overlapping, at most 1.5 line heights down); without positions the next block of the page. Blocks
    that open a new item (a «label:», a bullet, another consultation) or are section titles answer nothing. Two
    blocks to its right on the same line (any distance), or a block to the right and one below, make the place
    ambiguous (J-2: «구청 협의 여부:» | «예» | «아니오»)."""
    b = blocks[i]
    same = [x for x in blocks if x is not b and x["page"] == b["page"] and _texted(x)]
    box = _box(b)
    found: list[dict[str, Any]] = []
    if box is not None:
        x0, y0, x1, y1 = box
        h = max(1.0, y1 - y0)
        right, near, below = [], [], []
        for x in same:
            o = _box(x)
            if o is None:
                continue
            a0, b0, a1, b1 = o
            overlap_y = min(y1, b1) - max(y0, b0)
            if overlap_y >= 0.5 * min(h, max(1.0, b1 - b0)) and a0 >= x1 - 2:
                right.append((a0, x))
                if a0 - x1 <= ANSWER_GAP_PT:
                    near.append((a0 - x1, x))
            elif min(x1, a1) - max(x0, a0) > 0 and b1 <= y0 + 1 and y0 - b1 <= 1.5 * h:
                below.append((y0 - b1, x))
        if len(right) >= 2:
            return [x for _, x in sorted(right, key=lambda t: t[0])], True
        found = [min(c, key=lambda t: t[0])[1] for c in (near, below) if c]
    else:
        later = [x for x in same if x["seq"] > b["seq"]]
        if later:
            found = [min(later, key=lambda x: x["seq"])]
    found = [x for x in found if not extract.is_section_title(x)
             and (_answer_value(x.get("text") or "") or not _new_item((x.get("text") or "").split("\n")[0]))]
    return found, len(found) > 1


# a page-number line («- 1 -», «1», «1 / 3», «Page 2»): by position it never qualifies a line above it, and when it is
# all that lies below a line the first block of the next page follows that line (K-2 b)
_PAGE_NUMBER = re.compile(r"^\s*(?:[-–—]\s*)?\d{1,3}(?:\s*[-–—])?\s*$|^\s*\d{1,3}\s*/\s*\d{1,3}\s*$"
                          r"|^\s*(?:page|p\.)\s*\d{1,3}\s*$", re.I)


def _following(blocks: list[dict[str, Any]], i: int, lay: "_Layout | None" = None) -> list[int]:
    """The blocks that follow block i (pictures aside): by position every block to its right on the same line, every
    horizontally overlapping block on the next line below it (at most 1.5 line heights down, as before) and, since
    an earlier revision (K-2 b: a blank line or a gap no longer hides a note), the nearest line of horizontally overlapping blocks
    below it in its section at any distance; page-number lines aside; when nothing but page-number lines lies below it
    on its page, the first block of the next page; without positions the next block in reading order."""
    b = blocks[i]
    box = _box(b)
    if box is None:
        k = next((k for k in range(i + 1, len(blocks)) if _texted(blocks[k])), None)
        return [k] if k is not None else []
    x0, y0, x1, y1 = box
    h = max(1.0, y1 - y0)
    out: list[int] = []
    below: list[tuple[float, int, bool]] = []      # (gap, block, in the same section)
    below_any = False
    for k, x in enumerate(blocks):
        if k == i or x["page"] != b["page"] or not _texted(x):
            continue
        o = _box(x)
        if o is None:
            continue
        a0, b0, a1, b1 = o
        overlap_y = min(y1, b1) - max(y0, b0)
        if overlap_y >= 0.5 * min(h, max(1.0, b1 - b0)) and a0 >= x1 - 2:
            out.append(k)
        elif b1 <= y0 + 1 and not _PAGE_NUMBER.match(x.get("text") or ""):
            below_any = True
            if min(x1, a1) - max(x0, a0) > 0:
                below.append((y0 - b1, k, lay is None or lay.title_of[k] == lay.title_of[i]))
    nearest = min((g for g, _, same in below if same), default=None)
    reach = max(1.5 * h, nearest + 0.5 * h) if nearest is not None else 1.5 * h
    out += [k for g, k, same in sorted(below) if g <= 1.5 * h or (same and g <= reach)]
    if not below_any:
        k = next((k for k in range(len(blocks)) if blocks[k]["page"] > b["page"] and _texted(blocks[k])), None)
        if k is not None:
            out.append(k)
    return out


# ---- J-1: completion sentences ----------------------------------------------------------------------------------
#
# (lead decision J-1, an earlier revision; it replaces I-1a's blocklist) Plans most often state the consultation as one sentence
# under its own heading: «7. 구청 협의» over «□ 구청장 승인 및 현장 책임자 배치 협의 완료». A text line (never a table cell)
# that the reader above leaves as other wording or as an unanswered label is «yes» only when its words are one of
# these shapes, bound to the act, and nothing around it holds it; any other sentence keeps its I-1 kind (판단 유보).
#   (a) one line, after one leading bullet or number:
#         ACT PREDICATE                                «구청 협의 완료», «구청장 사전 승인 받음», «구청과 협의함»
#         ACT 및 <at most 4 neutral words> NOUN PREDICATE «구청장 승인 및 현장 책임자 배치 협의 완료»
#   (b) the only body line of a section whose heading is exactly «[number] ACT», optionally followed by «결과» (no
#       parenthesis, no other word): PREDICATE, «협의 PREDICATE» or «승인 PREDICATE» («7. 구청 협의» / «□ 완료»)
#   ACT       구청(와/과/의) 협의, 구청장 승인 or 구청장 동의, with up to two of «사전», «최종», «공식» between the office
#             word and the act noun
#   NOUN      협의, 승인 or 동의: the word right before the predicate is always an act noun
#   PREDICATE 완료, 완료함, 완료하였음, 완료했음; 협의함, 협의하였음 (of 협의); 승인 받음, 승인을 받음, 승인받음 (of
#             승인); 동의 받음 (of 동의); 득, 득함 directly after 승인; then optionally one parenthesised full date on or
#             before the reference date (`reference_date`) and a final period
#   neutral   a Hangul word of two syllables or more that is no act noun, predicate, answer token, «및» or plan word
#             («계획», «일정», «추진», «예정», «향후»)
# Context that holds such a line (it stays other wording, «unclear»): the section title above it holds «계획», «일정»,
# «추진», «예정» or «향후»; the next line or the following block is led by «-», «※» or «단», is indented further, or is
# a «label:» line about the act or a remark (`_QUALIFYING_LABEL`); a following line or block that is no new heading
# and no «label:» line (a sentence, a bullet, a table: reviewer A 2), by position also a block to its right on the same
# line; another line of its section led by «※» or «단», or by a tick («●», «V», «✓», «☑», «○»), and, a
# document whose lines are ticked («■ …») when this line is led by an empty box («□ …»); a picture in its section that
# is not decoration (kordoc_bridge.unread_state, J-6: none is without a position); in a section whose heading names
# the act, a heading that says more than «[number] ACT [결과]» or any other body line or table (as before); OCR
# anywhere in the line or in its section's heading (scan guard). A section title is never a completion sentence.
# (lead decision K-2): by position the following block is the nearest horizontally overlapping block below
# in the section at any distance, and the next page's first block when only a page-number line lies below; «- 단, …»
# is a note like «단, …»; a following line numbered as a sub-item («1)», «가)», «(1)», «(가)», «①») under a line that
# is not numbered as deeply is part of that line and holds it whatever it says (as an indented line does); a «list»
# block numbered «N)» and a heading numbered deeper than the title of the line's section («가. 협의 내용» under «7. 구청
# 협의») are no section titles here: they hold like any other block. The same reading holds a colon answer (K-2 c):
# every following line or block holds it but a «label:» line (other than those of `_QUALIFYING_LABEL`) and a section
# title; a blank line inside a block still ends an answer.
_ONE_LEAD = re.compile(r"^\s*(?:[□ㅇ○◯•·*▶■◦\-–※]|[가-하A-Za-z][.)]|\(?\d{1,2}[.)])[ \t]*")
_EMPTY_BOX_LEAD = re.compile(r"^\s*[□☐○◯]")
_TICK_LEAD = re.compile(r"^\s*[■☑☒▣✓✔√◉]")
_J1_MOD = r"(?:(?:사전|최종|공식)\s*){0,2}"
_J1_ACT = {"협의": rf"구청\s*(?:와|과|의)?\s*{_J1_MOD}협의",
           "승인": rf"구청\s*장\s*{_J1_MOD}승인",
           "동의": rf"구청\s*장\s*{_J1_MOD}동의"}
_J1_DONE = r"완료(?:함|하였음|했음)?"
_J1_PRED = {"협의": rf"\s*(?:{_J1_DONE}|함|하였음)",
            "승인": rf"\s*(?:{_J1_DONE}|을?\s*받음|득함?)",
            "동의": rf"\s*(?:{_J1_DONE}|받음)"}
_J1_LEAD = r"^\s*(?:(?:[□ㅇ○◯•·*▶■◦\-–※]|[가-하A-Za-z][.)]|\(?\d{1,2}[.)])[ \t]*)?"
_J1_TAIL = (r"(?:\s*[(（]\s*(?P<date>20\d{2}\s*(?:[./-]|년)\s*\d{1,2}\s*(?:[./-]|월)\s*\d{1,2}\s*(?:일|\.)?)\s*[)）])?"
            r"\s*[.。]?\s*$")
_J1_ONE = re.compile(_J1_LEAD + "(?:" + "|".join(_J1_ACT[n] + _J1_PRED[n] for n in _J1_ACT) + ")" + _J1_TAIL)
_J1_AND = re.compile(_J1_LEAD + "(?:" + "|".join(_J1_ACT.values()) + r")\s*및\s+(?P<slot>(?:[가-힣]+\s+){0,4})(?:"
                     + "|".join(n + p for n, p in _J1_PRED.items()) + ")" + _J1_TAIL)
_J1_HEADING = re.compile(r"^\s*(?:(?:\(?\d{1,2}[.)]|[ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩⅪⅫ]{1,3}[.)]?|[IVX]{1,4}[.)]|[가-하][.)])\s*)?(?:"
                         + "|".join(_J1_ACT.values()) + r")(?:\s*결과)?\s*$")
_J1_BODY = re.compile(_J1_LEAD + rf"(?:{_J1_DONE}|협의\s*(?:{_J1_DONE}|함|하였음)|승인\s*(?:{_J1_DONE}|을?\s*받음|득함?)"
                      r"|동의\s*받음)" + _J1_TAIL)
_J1_NOT_NEUTRAL = frozenset({"협의", "승인", "동의", "및", "완료", "완료함", "완료하였음", "완료했음", "협의함", "협의하였음",
                             "받음", "득", "득함", "계획", "일정", "추진", "예정", "향후"}) | YES_TOKENS | NO_TOKENS
_PLAN_WORDS = re.compile(r"계획|일정|추진|예정|향후")
_SUB_LEAD = re.compile(r"^\s*(?:[-–]|※|단(?![가-힣]))")     # a following line that qualifies the one above
_NOTE_LEAD = re.compile(r"^\s*(?:[-–]\s*)?(?:※|단(?![가-힣]))")  # a note anywhere in the section («- 단, …»: an earlier revision)
_TICK_ELSEWHERE = re.compile(r"^\s*(?:[●✓☑○]|V(?![A-Za-z]))")
_IMAGE_REF = re.compile(r"!\[image\]\(([^)]+)\)")
# the levels of item numbering in Korean documents (K-2 d): Ⅰ. > 1. > 가. > 1) > 가) > (1) > (가) > ①
_HANGUL_NUM = "가나다라마바사아자차카타파하"
_LEVELS = [(re.compile(r"^\s*(?:[ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩⅪⅫ]{1,3}|[IVX]{1,4})\s*[.)]"), 0),
           (re.compile(r"^\s*\d{1,2}\s*\.(?!\d)"), 1),
           (re.compile(rf"^\s*[{_HANGUL_NUM}]\s*\."), 2),
           (re.compile(r"^\s*\d{1,2}\s*\)"), 3),
           (re.compile(rf"^\s*[{_HANGUL_NUM}]\s*\)"), 4),
           (re.compile(r"^\s*[(（]\s*\d{1,2}\s*[)）]"), 5),
           (re.compile(rf"^\s*[(（]\s*[{_HANGUL_NUM}]\s*[)）]"), 6),
           (re.compile(r"^\s*[①-⑳]"), 7)]
_SUB_LEVEL = 3          # «1)» and deeper number sub-items, never sections


def _level(line: str) -> int | None:
    """The numbering level of a line («7. 구청 협의»: 1, «가. 협의 내용»: 2, «1) 최종 결재»: 3, …), None when unnumbered."""
    return next((lv for rx, lv in _LEVELS if rx.match(line or "")), None)


def _sub_item(line: str, above: str) -> bool:
    """Whether `line` is numbered as a sub-item of the line `above` (K-2): «1)», «가)», «(1)», «(가)» or «①» under a
    line that is not numbered as deeply («구청 협의: 완료» / «1) 최종 결재: 미완료»); «2)» under «1)» is a sibling."""
    lv, top = _level(line), _level(above)
    return lv is not None and lv >= _SUB_LEVEL and (top is None or lv > top)


def _sub_heading(lay: "_Layout", i: int, k: int) -> bool:
    """Whether section title k after block i is a sub-heading of i's section rather than a new section (K-2 d): a
    «list» line numbered «N)» (kordoc emits such lines as «list» and `extract.layout_kind` promotes them to titles), or
    a heading numbered deeper than the title of i's section («가. 협의 내용» under «7. 구청 협의»; under an unnumbered
    title or none, «가.» and deeper)."""
    b = lay.blocks[k]
    text = (b.get("text") or "").strip()
    if b.get("kind") == "list" and _level(text) == _SUB_LEVEL:
        return True
    lv = _level(text)
    t = lay.title_of[i]
    top = _level((lay.blocks[t].get("text") or "").strip()) if t is not None else None
    return lv is not None and (lv > top if top is not None else lv >= 2)


def _date_ok(m: re.Match, ref: date | None) -> bool:
    """A parenthesised date after the predicate is a full date on or before the reference date (none: True)."""
    if not m.group("date"):
        return True
    _, d = _whole_date(m.group("date"))
    return d is not None and ref is not None and d <= ref


def _form_a(line: str, ref: date | None = None) -> bool:
    """Whether a line is one of the completion shapes (a) of J-1 (its words only; the place is `_completion`'s)."""
    m = _J1_ONE.match(line or "")
    if m is None:
        m = _J1_AND.match(line or "")
        if m is None or not all(len(w) >= 2 and w not in _J1_NOT_NEUTRAL for w in (m.group("slot") or "").split()):
            return False
    return _date_ok(m, ref)


def _form_b(line: str, ref: date | None = None) -> bool:
    """Whether a line is the body of shape (b) of J-1: PREDICATE, «협의 PREDICATE» or «승인 PREDICATE»."""
    m = _J1_BODY.match(line or "")
    return m is not None and _date_ok(m, ref)


def completion_kind(line: str, ref: date | None = None) -> str | None:
    """«yes» for a line of completion shape (a), None for anything else (the words only, see the comment above; since
    an earlier revision no sentence is «no»: a negative sentence is other wording)."""
    return "yes" if _form_a(line, ref) else None


def _is_table(b: dict[str, Any]) -> bool:
    return bool(b.get("table")) or _grid(b) is not None


def _has_line(b: dict[str, Any]) -> bool:
    """Whether a block holds a line of text for J-1: not a picture (kordoc names its image file in the text; whether
    a picture may hold text is the unread state's question, kordoc_bridge.unread_state) and not empty."""
    return _texted(b)


def _pictures(b: dict[str, Any]) -> list[str]:
    """The pictures a block shows: an image block, or «![image](…)» references in its text or cells."""
    if b.get("kind") == "image":
        return [(b.get("text") or "").strip()]
    return _IMAGE_REF.findall(b.get("text") or "")


def _indent(line: str) -> int:
    return len(line.expandtabs(4)) - len(line.expandtabs(4).lstrip(" "))


class _Layout:
    """The sections of one document as J-1 reads them: the section title above each block, the only body line of a
    section, whether any text line is led by a tick («■ …»: then «□ …» lines are unticked checklist items), and the
    pictures the parse found to be decoration (J-6)."""

    def __init__(self, blocks: list[dict[str, Any]], decoration: Iterable[str] = ()):
        self.blocks = blocks
        self.decoration = frozenset(decoration)
        self.title_of: list[int | None] = []
        cur: int | None = None
        for k, b in enumerate(blocks):
            self.title_of.append(cur)
            if extract.is_section_title(b):
                cur = k
        self.ticked = any(_TICK_LEAD.match(ln) for b in blocks if not _is_table(b)
                          for ln in (b.get("text") or "").split("\n"))
        self._sole: dict[int, tuple[int, int, int] | None] = {}

    def title_text(self, i: int) -> str:
        t = self.title_of[i]
        return (self.blocks[t].get("text") or "") if t is not None else ""

    def act_title(self, i: int) -> int | None:
        """The section title above block i when it names the consultation act, else None."""
        t = self.title_of[i]
        return t if t is not None and _ACT_RE.search(self.blocks[t].get("text") or "") else None

    def exact_title(self, i: int) -> int | None:
        """The section title above block i when it is exactly «[number] ACT [결과]» (J-1 form b), else None."""
        t = self.title_of[i]
        return t if t is not None and _J1_HEADING.match(self.blocks[t].get("text") or "") else None

    def section(self, i: int) -> range:
        """The blocks of the section holding block i (from its title, or the start, to the next title)."""
        t = self.title_of[i]
        end = next((k for k in range(i + 1, len(self.blocks)) if extract.is_section_title(self.blocks[k])),
                   len(self.blocks))
        return range(t + 1 if t is not None else 0, end)

    def sole(self, t: int) -> tuple[int, int, int] | None:
        """(block, line start, line end) of the only body line of the section opened by title t; None when the
        section has no body line, more than one (over all its blocks), or a table. Pictures hold no line."""
        if t not in self._sole:
            body = []
            for k in range(t + 1, len(self.blocks)):
                if extract.is_section_title(self.blocks[k]):
                    break
                if _has_line(self.blocks[k]):
                    body.append(k)
            found = None
            if len(body) == 1 and not _is_table(self.blocks[body[0]]):
                text = self.blocks[body[0]].get("text") or ""
                lines = [(m.start(), m.end()) for m in re.finditer(r"[^\n]+", text) if m.group(0).strip()]
                if len(lines) == 1:
                    found = (body[0], lines[0][0], lines[0][1])
            self._sole[t] = found
        return self._sole[t]

    def sole_body(self, i: int) -> bool:
        """Whether block i holds the only body line of a section with a form-(b) heading."""
        t = self.exact_title(i)
        s = self.sole(t) if t is not None else None
        return s is not None and s[0] == i

    def act_body(self, i: int) -> bool:
        """Whether block i is a body block holding text (no title, no picture) of a section whose title names the act
        (K-1: whatever it says is about the consultation)."""
        b = self.blocks[i]
        return self.act_title(i) is not None and not extract.is_section_title(b) and _has_line(b)


# a «label:» line that qualifies the statement above it rather than opening another item: its label begins with an act
# noun, after at most the modifiers of J-1 («승인 예정일:», «최종 승인일:», «협의 결과:»; «입주민 동의 여부:» is another
# item), is the remarks label («비고:», as a remarks cell holds a table's answers, J-2), or is nothing but a field
# suffix of `_LABEL_TAIL` («여부:», «일자:», «일:», «확인란:», «란:», «결과:»: the label of the line above, wrapped)
_QUALIFYING_LABEL = re.compile(r"^\s*(?:(?:(?:사전|최종|공식)\s*){0,2}(?:협의|승인|동의)|비\s*고"
                               r"|(?:여부|일자|일|확인\s*란|란|결과)\s*[:：]\s*$)")


def _holds(ln: str, line: str, indented: bool) -> bool:
    """Whether a following line `ln` (the next line, or the first line of a following block that is no section
    title) holds the line `line` above it (J-1, reviewer A 2; for answers too, K-2 c): it is led by «-», «※»
    or «단», is indented further, is numbered as a sub-item of `line` (`_sub_item`), or is anything but a «label:»
    line, a «label:» line about the act or a remark (`_QUALIFYING_LABEL`) holding too."""
    if _SUB_LEAD.match(ln) or indented or _sub_item(ln, line):
        return True
    label = _FIELD_START.match(_ONE_LEAD.sub("", ln, count=1))
    return not label or bool(_QUALIFYING_LABEL.search(label.group(0)))


def _held(lay: _Layout, i: int, ls: int, le: int, strict: bool) -> list[dict[str, Any] | None] | None:
    """What holds the line [ls, le) of block i (None when nothing does; else the blocks that do, None standing for a
    line of block i itself): the next non-blank line of the block (for an answer, `strict` False, the very next line:
    a blank line ends it), else the first line of each following block (`_following`), when `_holds` says so. A
    section title never holds, but a «list» line numbered «N)» and a deeper-numbered sub-heading are no section
    titles here (`_sub_heading`, K-2 d)."""
    blocks = lay.blocks
    text = blocks[i].get("text") or ""
    line = text[ls:le]
    later = text[le:].split("\n")[1:]
    if strict:
        nxt = next((ln for ln in later if ln.strip()), None)
    else:  # an answer: the very next line (a blank line ends it)
        nxt = later[0] if later and later[0].strip() else ("" if later else None)
    cands: list[tuple[str, dict[str, Any] | None]] = []
    if nxt:
        cands.append((nxt, None))
    elif nxt is None:
        for k in _following(blocks, i, lay):
            if extract.is_section_title(blocks[k]) and not _sub_heading(lay, i, k):
                continue
            first = next((ln for ln in (blocks[k].get("text") or "").split("\n") if ln.strip()), "")
            cands.append((first, blocks[k]))
    held: list[dict[str, Any] | None] = []
    box = _box(blocks[i])
    for ln, nb in cands:
        o = _box(nb) if nb is not None else None
        indented = (o[0] > box[0] + 4.0) if (o is not None and box is not None) else _indent(ln) > _indent(line)
        if _holds(ln, line, indented):
            held.append(nb)
    return held or None


def _section_holds(lay: _Layout, i: int, ls: int) -> bool:
    """Whether the section of block i holds its completion line starting at `ls` (J-1): a plan heading, a «※» or
    «단» note (also «- 단, …») or a tick on another line of the section, a picture in it that is not
    decoration, (since an earlier revision) a
    document whose lines are ticked while this line is led by an empty box, and in a section whose heading names the
    act: a heading that says more than «[number] ACT [결과]» («7. 구청 협의(미완료)», «7. 구청장 승인 (해당 없음)»: the
    reader cannot tell what the rest says of the act, J-1), or (as before) any other body line or a table: the line
    must be its only body line («7. 구청 협의» / «□ 미완료» / «□ 구청장 승인 완료» holds)."""
    if _PLAN_WORDS.search(lay.title_text(i)):
        return True
    t = lay.act_title(i)
    text = lay.blocks[i].get("text") or ""
    if t is not None and (lay.exact_title(i) is None or lay.sole(t) != (i, ls, _line_end(text, ls))):
        return True
    if lay.ticked and _EMPTY_BOX_LEAD.match(text[ls:_line_end(text, ls)]):
        return True
    for k in lay.section(i):
        b = lay.blocks[k]
        if any(p not in lay.decoration for p in _pictures(b)):
            return True
        if b.get("kind") == "image" or _is_table(b):
            continue
        for m in re.finditer(r"[^\n]+", b.get("text") or ""):
            if k == i and m.start() == ls:
                continue
            if _NOTE_LEAD.match(m.group(0)) or _TICK_ELSEWHERE.match(m.group(0)):
                return True
    return False


def _completion(d: dict[str, Any], lay: _Layout, i: int, ls: int, le: int, ref: date | None) -> Statement | None:
    """The completion sentence on the line [ls, le) of text block i: «yes» when its words have an allowed shape and
    nothing around it holds it, «unclear» (other wording, with what holds it in the evidence) when something does (see
    the comment above); None when the words have no allowed shape (the line keeps its I-1 kind)."""
    b = lay.blocks[i]
    if extract.is_section_title(b) or _is_table(b):
        return None
    text = b.get("text") or ""
    line = text[ls:le]
    if not _form_a(line, ref):
        t = lay.exact_title(i)
        if t is None or lay.sole(t) != (i, ls, le) or not _form_b(line, ref):
            return None
    said = _said(_ONE_LEAD.sub("", line, count=1))
    evs = [_spans_ev(d, b, [(ls, le)], said)]
    t = lay.act_title(i)
    if t is not None:
        head = lay.blocks[t].get("text") or ""
        if not _ACT_RE.search(line):
            said = f"{_said(head)} {said}"
        evs.append(_spans_ev(d, lay.blocks[t], [(0, len(head))], head))
    held = _held(lay, i, ls, le, strict=True)
    if held or _section_holds(lay, i, ls):
        for nb in held or []:
            if nb is not None:
                nt = nb.get("text") or ""
                evs.append(_spans_ev(d, nb, [(0, len(nt))], nt))
        return Statement("unclear", said, evs)
    return Statement("yes", said, evs)


def _block_statements(d: dict[str, Any], blocks: list[dict[str, Any]], i: int, ref: date | None,
                      lay: _Layout | None = None) -> list[Statement]:
    """The statements of block i: a table cell by cell (`_grid_reads`), text label by label; an empty label ending a
    text block takes a whole answer value from the block to its right or below (`_answer_blocks`). A section title
    («7. 구청 협의») never takes an answer from elsewhere. A non-empty answer that what follows qualifies or continues
    is other wording (`_held`). A text line left as other wording or as an unanswered label may be a completion
    sentence (J-1, `_completion`), and so may the only body line of a section headed exactly by the act."""
    b = blocks[i]
    rows = _grid(b)
    if rows is not None:
        return [Statement(st.kind, st.said, [_spans_ev(d, b, st.spans, st.said)]) for st in _grid_reads(rows, ref)]
    lay = lay or _Layout(blocks)
    out: list[Statement] = []
    title = extract.is_section_title(b)
    text = b.get("text") or ""
    done: set[int] = set()  # line starts read as a completion sentence (two labels on one line give one statement)
    for st in _text_reads(text, 0, ref):
        kind, said, evs = st.kind, st.said, [_spans_ev(d, b, st.spans, st.said)]
        borrowed = False
        tail = (i, st.spans[0][1])  # the block and offset where the answer ends
        if st.open and not title:
            cands, ambiguous = _answer_blocks(blocks, i)
            borrowed = bool(cands)
            if ambiguous:  # an answer to the right and one below, or two blocks to the right: which one is not told
                kind = "doubt"
                for nb in cands:
                    said = f"{said} {(nb.get('text') or '').strip()}"
                    evs.append(_spans_ev(d, nb, [(0, len(nb.get("text") or ""))], nb.get("text") or ""))
            elif cands:
                nb = cands[0]
                ans = (nb.get("text") or "").strip()
                kind = st.decided(answer_kind(ans, st.date, ref)) if _answer_value(ans, st.date) else "unclear"
                said = f"{said} {ans}"
                evs.append(_spans_ev(d, nb, [(0, len(nb.get("text") or ""))], ans))
                k = next(k for k, x in enumerate(blocks) if x is nb)
                tail = (k, len(nb.get("text") or ""))
        if kind in ("unclear", "label") and not borrowed and not title:
            s0, e0 = st.spans[0]
            ls, le = text.rfind("\n", 0, s0) + 1, _line_end(text, s0)
            if e0 <= le:  # the statement stays on its line (no continuation taken)
                if ls in done:
                    continue
                c = _completion(d, lay, i, ls, le, ref)
                if c is not None:
                    done.add(ls)
                    out.append(c)
                    continue
        elif kind in ("yes", "no") and not title:
            k, end = tail
            ktext = blocks[k].get("text") or ""
            held = _held(lay, k, ktext.rfind("\n", 0, max(0, end - 1)) + 1, _line_end(ktext, max(0, end - 1)),
                         strict=False)
            if held:
                kind = "unclear"
                for nb in held:
                    if nb is not None:
                        nt = nb.get("text") or ""
                        said = f"{said} {nt.strip()}"
                        evs.append(_spans_ev(d, nb, [(0, len(nt))], nt))
        out.append(Statement(st.settled(kind), said, evs))
    if not out and not title and lay.sole_body(i):  # form (b): the section's only line names no act itself
        sole = lay.sole(lay.exact_title(i))  # type: ignore[arg-type]
        c = _completion(d, lay, i, sole[1], sole[2], ref) if sole else None
        if c is not None:
            out.append(c)
    return out


# The document's own date (J-4): a whole label «작성일», «신청일» or «제출일», also «작성일자», «작성 일자»,
# «신청일자», «제출일자» (K-3, a regression), at the start of a line (one bullet aside) or alone in a table cell,
# with a full date after it (in the cell to its right): «결과보고서 제출일(자)», «참가 신청일(자)» are other dates
_OWN_DATE_LINE = re.compile(r"^\s*(?:(?:[□ㅇ○◯•·*▶■◦\-–※]|[가-하A-Za-z][.)]|\(?\d{1,2}[.)])\s*)?"
                            r"(?:작성|신청|제출)\s*일(?:\s*자)?(?![가-힣])\s*[:：]?\s*")


def _stated_date(blocks: list[dict[str, Any]]) -> tuple[date | None, bool]:
    """(the earliest date a document states as its own: a whole «작성일(자)», «신청일(자)» or «제출일(자)» label, typed;
    whether such a date was read by OCR)."""
    found: list[date] = []
    ocr = False

    def take(b: dict[str, Any], start: int, rest: str, base: int) -> None:
        nonlocal ocr
        r = extract.parse_date_range(rest[:24])
        if not r or not re.match(r"\s*20\d{2}", rest[:24]):
            return
        if text_ocr(b, None, (start, base + len(r[2]) + (len(rest[:24]) - len(rest[:24].lstrip())))):
            ocr = True
        else:
            found.append(date.fromisoformat(r[0]))

    for b in blocks:
        text = b.get("text") or ""
        rows = _grid(b)
        if rows is not None:
            for row in rows:
                for c, (cell, off) in enumerate(row):
                    m = _OWN_DATE_LINE.match(cell)
                    if not m:
                        continue
                    if cell[m.end():].strip():
                        take(b, off, cell[m.end():], off + m.end())
                    elif c + 1 < len(row):
                        take(b, off, row[c + 1][0], row[c + 1][1])
            continue
        pos = 0
        for line in text.split("\n"):
            m = _OWN_DATE_LINE.match(line)
            if m:
                take(b, pos, line[m.end():], pos + m.end())
            pos += len(line) + 1
    return (min(found) if found else None), ocr


def reference_date(ctx: Any, d: dict[str, Any], blocks: list[dict[str, Any]]) -> date | None:
    """The date a date answer of document `d` must not be after (J-4): the earliest of the document's own date
    (`_stated_date`), the application's, and the day the bundle was received (the case was made). None (undatable)
    when one of those dates was read by OCR, or none is known."""
    own, ocr = _stated_date(blocks)
    if ocr:
        return None
    dates = [own] if own is not None else []
    for a in ctx.docs_of("application"):
        if a["id"] == d["id"]:
            continue
        stated, a_ocr = _stated_date(store.list_blocks(a["id"]))
        if a_ocr:
            return None
        if stated is not None:
            dates.append(stated)
    made = (getattr(ctx, "case", None) or {}).get("created_at")
    try:
        if made:
            dates.append(date.fromtimestamp(float(made)))
    except (TypeError, ValueError, OverflowError, OSError):
        pass
    return min(dates) if dates else None


def _body_statement(d: dict[str, Any], lay: _Layout, i: int) -> Statement:
    """K-1: a body block of a section whose title names the act and that yields no statement («7. 구청 협의» /
    «□ 미완료», «□ 승인 대기», a table of other words) is other wording, quoting its first line under the title (an earlier revision
    read nothing there, so a yes elsewhere settled 충족)."""
    b = lay.blocks[i]
    text = b.get("text") or ""
    m = re.search(r"[^\n]*\S[^\n]*", text)
    ls, le = (m.start(), m.end()) if m else (0, len(text))
    line = text[ls:le]
    t = lay.act_title(i)
    head = (lay.blocks[t].get("text") or "") if t is not None else ""
    said = _said(f"{head} {_ONE_LEAD.sub('', line, count=1)}")
    evs = [_spans_ev(d, b, [(ls, le)], line)]
    if t is not None:
        evs.append(_spans_ev(d, lay.blocks[t], [(0, len(head))], head))
    return Statement("unclear", said, evs)


def _doc_statements(d: dict[str, Any], blocks: list[dict[str, Any]],
                    ref_of: Callable[[], date | None]) -> list[Statement]:
    """Every consultation statement of one document in reading order: the blocks that name the act or a
    consultation, the only body line of a section headed exactly by the act (J-1 form b), and (K-1) every
    other body block of a section whose title names the act: one that yields no statement is other wording
    (`_body_statement`). `ref_of` gives the reference date, looked up once, when the first such block is met."""
    out: list[Statement] = []
    lay = _Layout(blocks, unread_state(d).get("decoration") or ())
    ref: date | None = None
    looked = False
    for i, b in enumerate(blocks):
        text = b.get("text") or ""
        named = bool(_ACT_RE.search(text) or _MENTION_RE.search(text) or lay.sole_body(i))
        body = lay.act_body(i)
        if not (named or body):
            continue
        if not looked:
            ref, looked = ref_of(), True
        found = _block_statements(d, blocks, i, ref, lay) if named else []
        out.extend(found or ([_body_statement(d, lay, i)] if body else []))
    return out


def consult_statements(ctx: Any) -> list[Statement]:
    """Every office-consultation statement in the plan and application (see the comments above), document by
    document in reading order."""
    out: list[Statement] = []
    for dt in ("plan", "application"):
        for d in ctx.docs_of(dt):
            blocks = store.list_blocks(d["id"])
            out.extend(_doc_statements(d, blocks, lambda d=d, blocks=blocks: reference_date(ctx, d, blocks)))
    return out


def consult_kinds(text: str, table: list[list[str]] | None = None, ref: date | None = None,
                  bboxes: list[dict[str, Any] | None] | None = None, more: list[str] | None = None,
                  kinds: dict[int, str] | None = None, decoration: list[str] | None = None) -> list[tuple[str, str]]:
    """(kind, said) of each statement of a document made of one block of text (« | » separates cells) and the blocks
    after it (`more`; `bboxes` for all of them), read as `consult_statements` reads a document; for tests and checks.
    `kinds`: block index -> kordoc block kind («heading» makes a section title, «image» a picture); `decoration`: the
    pictures the parse found to be decoration; `ref` defaults to today."""
    d = {"id": "d", "filename": "doc", "doc_type": "plan",
         "unread_json": json.dumps({"doc": [], "pages": {}, **({"decoration": decoration} if decoration else {})})}
    texts = [text, *(more or [])]
    boxes = bboxes or [None] * len(texts)
    blocks = [{"id": i + 1, "page": (boxes[i] or {}).get("page", 1), "seq": i + 1,
               "kind": "table" if (i == 0 and table) or " | " in t else (kinds or {}).get(i, "paragraph"),
               "text": t, "table": table if i == 0 else None, "bbox": boxes[i], "styled": True}
              for i, t in enumerate(texts)]
    return [(s.kind, s.said) for s in _doc_statements(d, blocks, lambda: ref or date.today())]


def _prefer_typed(stmts: list[Statement]) -> Statement | None:
    return next((s for s in stmts if not s.ocr), stmts[0] if stmts else None)


UNSETTLED = "구청 협의 답을 확정하지 못함 · 원문 확인"


@rule("consultation_answered")
def consultation_answered(ctx: Any, item: dict[str, Any]) -> Judgment:
    if not ctx.has_doc("plan") and not ctx.has_doc("application"):
        return _missing(item, "plan")
    t = _first(ctx, "manager_name", ["plan", "application", "staffing"])
    stmts = consult_statements(ctx)
    shown = _prefer_typed(stmts)
    if t is None:
        return _j(item, Verdict.SUPPLEMENT, "계획서·신청서에 현장 책임자 기재 없음", shown.evs if shown else [],
                  decided_by=_scanned_text(ctx, ["plan", "application", "staffing"]))
    if not stmts:
        return _j(item, Verdict.SUPPLEMENT, f"현장 책임자 {t.value} 기재 · 구청 협의 내용 없음", [_ev(t)],
                  decided_by=_scanned_text(ctx, ["plan", "application"]))
    answered = [s for s in stmts if s.kind != "label"]
    if answered and all(s.kind == "yes" for s in answered):  # a typed statement wins; read by OCR, the guard holds
        return _j(item, Verdict.MET, f"현장 책임자 {t.value} 배치 · 구청장 협의 기재", [_ev(t), *_prefer_typed(answered).evs])
    if answered and all(s.kind == "no" for s in answered):
        n = _prefer_typed(answered)
        return _j(item, Verdict.SUPPLEMENT, f"현장 책임자 {t.value} 배치 · 구청 협의 안 됨({n.said})", [_ev(t), *n.evs])
    # anything else: other wording, plans, doubt, a yes beside a no, or no answer at all
    s = _prefer_typed([x for x in answered if x.kind != "yes"] or stmts)
    said = s.said if len(s.said) <= 40 else s.said[:40] + "…"
    return _j(item, Verdict.DEFER, f"현장 책임자 {t.value} 배치 · {said} · {UNSETTLED}", [_ev(t), *s.evs])


# ---- preconditions -------------------------------------------------------------

_NIGHT_RE = re.compile(r"(?<!\d)(2[0-3]|0[0-4]|[0-4])\s*:\s*[0-5]\d\s*[~\-–]")


@precondition("has_night_program", sources=("schedule", "plan"))
def has_night_program(ctx: Any, item: dict[str, Any]) -> bool:
    """A schedule line starts at 20:00 or later (or before 05:00), or the plan/schedule says 야간. False only
    means «not found»: judge.evaluate_item holds the item when a searched document is missing or unread."""
    for _, b in _blocks(ctx, ["schedule", "plan"]):
        text = b["text"] or ""
        if "야간" in text or _NIGHT_RE.search(text):
            return True
    return False
