"""Ingest pipeline: files in -> cases with parsed, masked, classified, indexed, judged documents.

Stage order (each stage is owned by one module; see docs/ARCHITECTURE.md):
  unpack + group (classify) -> store copies -> parse (kordoc_bridge) -> mask (pii)
  -> doc type (classify) -> missing docs -> extract (extract) -> index (index) -> judge (judge)
In background mode (docassist.model_queue) the judge stage decides rule items only; model items are
judged afterwards by the queue's worker.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import tempfile
from datetime import date
from pathlib import Path
from typing import Any

from . import checks, classify, extract, index, judge, kordoc_bridge, model_queue, pii, store
from .config import get_settings
from .models import DOC_TYPE_LABELS, DocType


def _sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _store_copy(case_id: str, src: Path) -> Path:
    dst_dir = get_settings().files_dir / case_id
    dst_dir.mkdir(parents=True, exist_ok=True)
    dst = dst_dir / src.name
    n = 1
    while dst.exists():
        n += 1
        dst = dst_dir / f"{src.stem}_{n}{src.suffix}"
    shutil.copyfile(src, dst)
    return dst


# How a document's text was read. 2 = blocks carry OCR spans (value-level OCR provenance). 3 = OCR spans
# placed by position (OCR line boxes, lines split over paragraphs) and blank pages recorded. 4 = a page is
# recorded blank only when no kordoc warning says it may hold unread content. 5 = the unread state is
# recorded per page and per document apart from blank pages (every text-loss warning, pictures that may hold text),
# punctuation-only OCR lines are placed (kordoc_bridge.unread_state, BLANK_PAGES_REV). 6 = pictures are sized by
# their pixels and repeats, HWPX pictures by `sz`, `curSz` then `orgSz`, and a PDF page kordoc OCR'd only in regions
# keeps its pictures counted. 7 = a picture is decoration only in a header or footer band and small or
# repeated, never by size or repetition alone, and an HWPX use of unknown size makes its size unknown (J-6;
# the decoration found is recorded). A document read before is read again from its stored copy when its case is
# judged again (refresh_case) or receives a supplement (add_supplement); when that fails the document stays
# «unverified» for the confirm gate until a re-read succeeds or the reviewer resolves it (read before an earlier revision, its
# unread state is unknown and counts meanwhile: rules.unread_state).
PARSE_REV = 7


def _store_parse(doc_id: str, pd: Any) -> int:
    """Masked blocks (with OCR flags and spans) and the blank pages of a parsed document. Returns how many spans
    were masked."""
    blocks = []
    masked_total = 0
    for b in pd.blocks:
        text, n = pii.mask(b.text)  # masking keeps character positions: OCR spans stay valid
        masked_total += n
        table = pii.mask_table(b.table) if b.table else None
        blocks.append({"page": b.page, "seq": b.seq, "kind": b.kind, "text": text, "table": table,
                       "bbox": b.bbox, "styled": b.styled, "ocr_conf": b.ocr_confidence, "ocr_spans": b.ocr_spans})
    store.replace_blocks(doc_id, blocks)
    extract.record_block_styles(doc_id, pd.blocks)  # OCR blocks -> lower confidence
    unread = getattr(pd, "unread", None) or {"doc": [], "pages": {}}
    store.update_document(doc_id, blank_pages=json.dumps(list(getattr(pd, "blank_pages", None) or [])),
                          ocr_unplaced=json.dumps(list(getattr(pd, "ocr_unplaced", None) or [])),
                          unread_json=json.dumps(unread, sort_keys=True))
    return masked_total


def _parse_and_store(doc_ids_paths: list[tuple[str, Path]]) -> None:
    parsed = kordoc_bridge.parse_many([p for _, p in doc_ids_paths])
    for doc_id, p in doc_ids_paths:
        doc = store.get_document(doc_id)
        pd = parsed[str(p)]
        masked_total = _store_parse(doc_id, pd)
        dt, conf, method = classify.classify_document(doc["filename"], pd)
        parts = classify.document_parts(pd)  # several submitted documents in one file: flagged, not split
        store.update_document(
            doc_id, file_type=pd.file_type, page_count=pd.page_count, parse_ok=1 if pd.ok else 0,
            parse_error=pd.error, doc_type=dt.value, doc_type_conf=conf, doc_type_method=method,
            parts_json=json.dumps(parts, ensure_ascii=False) if parts else None,
            parse_rev=PARSE_REV if pd.ok else None,
        )
        store.audit("doc.parsed", doc["case_id"], doc_id, actor="system",
                    ok=pd.ok, pages=pd.page_count, masked=masked_total, doc_type=dt.value)
        if parts:
            store.audit("doc.merged_file", doc["case_id"], doc_id, actor="system", filename=doc["filename"],
                        parts=[{"page": p["page"], "doc_type": p["doc_type"]} for p in parts])


def _reread_failed(case_id: str, docs: list[dict[str, Any]], code: str) -> None:
    """The old text stays and judging goes on, but these documents' OCR provenance is unverified: the confirm
    gate names them (judge.unverified_documents) until a later re-read succeeds or the reviewer resolves them.
    Codes only: no exception text (it can quote document text)."""
    for d in docs:
        store.execute("UPDATE documents SET reread_error=? WHERE id=?", (code, d["id"]))
    if docs:
        store.audit("doc.reread_failed", case_id, case_id, actor="system", code=code, docs=[d["id"] for d in docs])


def reread_old_documents(case_id: str) -> int:
    """Documents read before the current OCR provenance (parse_rev < PARSE_REV) are read again from their
    stored copies, so their values carry it. The document type stays as it is (a reviewer may have set it).
    A copy that is gone, or that the engine cannot read again, keeps its old text and the document is marked
    unverified (`reread_error`, a code); a successful re-read clears that. A document without any stored copy
    (never ingested from a file) is left as it is. Returns how many were read again."""
    old = [d for d in store.list_documents(case_id, include_superseded=True)
           if d.get("parse_ok") and (d.get("parse_rev") or 0) < PARSE_REV and d.get("stored_path")]
    gone = [d for d in old if not Path(d["stored_path"]).is_file()]
    todo = [d for d in old if d not in gone]
    _reread_failed(case_id, gone, "missing_file")
    if not todo:
        return 0
    try:
        parsed = kordoc_bridge.parse_many([d["stored_path"] for d in todo])
    except Exception:  # noqa: BLE001 - the old text stays; judging goes on (the documents stay unverified)
        _reread_failed(case_id, todo, "engine_failed")
        return 0
    n = 0
    failed = []
    for d in todo:
        pd = parsed.get(str(d["stored_path"]))
        if pd is None or not pd.ok:
            failed.append(d)
            continue
        _store_parse(d["id"], pd)
        parts = classify.document_parts(pd)
        store.update_document(d["id"], page_count=pd.page_count, parse_rev=PARSE_REV, reread_error=None,
                              parts_json=json.dumps(parts, ensure_ascii=False) if parts else None)
        store.audit("doc.reread", case_id, d["id"], actor="system", pages=pd.page_count)
        n += 1
    _reread_failed(case_id, failed, "parse_failed")
    return n


merged_parts = classify.merged_parts  # document type -> merged file (and page) that seems to hold it


def doc_type_label(key: str, doc_names: dict[str, Any] | None = None) -> str:
    """Korean name of a built-in document type or of a paper a criteria pack names (`doc_names`)."""
    if key in {d.value for d in DocType}:
        return DOC_TYPE_LABELS[DocType(key)]
    entry = (doc_names or {}).get(key)
    return str(entry.get("label") or key) if isinstance(entry, dict) else str(key)


def _note_missing(case_id: str, criteria: dict[str, Any]) -> list[str]:
    """Record the case's missing papers under `criteria` (case meta `missing_docs`) and return their keys. A
    built-in type a merged file seems to hold carries where (`in_file`, `page`). A paper the pack names is found
    only by a file name or a page title: when a later page of a submitted file is titled so it carries where too,
    and when the case holds content nobody read (a scan, a file that could not be read) it carries `unread`, so
    the opinion says «확인 필요» instead of asking for a paper that may be there (as the judge holds its items)."""
    docs = store.list_documents(case_id)
    present = {d["doc_type"] for d in docs}
    # papers a criteria pack names beside the built-in types and still asks for
    named = checks.required_names(criteria)
    titled = ([{"filename": d["filename"], "title": classify.doc_title(store.list_blocks(d["id"]))[0]}
               for d in docs] if named else None)
    missing = classify.missing_docs(present, criteria.get("required_docs", []), named, titled)
    inside = merged_parts(docs)  # a «missing» type that a merged file seems to hold carries where
    ctx = judge.CaseContext(case={"id": case_id}, documents=docs, fields=[], criteria=criteria) if named else None
    out = []
    for m in missing:
        entry: dict[str, Any] = {"doc_type": m, "label": doc_type_label(m, named)}
        if m in inside:
            entry.update(in_file=inside[m]["filename"], page=inside[m]["page"])
        elif ctx is not None and m in named:
            entry.update(checks.named_state(ctx, m) or {})
        out.append(entry)
    store.merge_case_meta(case_id, missing_docs=out)
    return missing


def refresh_case(case_id: str, background: bool | None = None) -> dict[str, Any]:
    """Recompute missing docs, extracted values, index and judgments for a case.

    background None follows docassist.model_queue: model items may still be pending when this returns.
    Callers that compare judgments right after the re-run (supplement re-review, manual document type)
    pass False. Background work still running for the case's older run stops first (model_queue.cancel):
    the index is rebuilt here and the new run replaces the old one. If the refresh fails, the latest run's job
    comes back (model_queue.resume) before the error goes up; once the refresh has moved the input revision the job
    closes its pending items as 판단 유보 naming the failure («다시 판정이 실패해 …», inside a supplement «보완자료
    반영이 실패해 …»: model_queue.note_failure). One case operation (store.case_operation): a second refresh,
    a supplement or a document type change of the case waits."""
    with store.case_operation(case_id, "refresh"):
        model_queue.cancel(case_id)
        try:
            criteria, fp = judge._current_table()  # noqa: SLF001 - the table and its fingerprint as one reading
            store.bump_input_rev(case_id)  # a re-judgment starts: the previous run no longer confirms an opinion
            reread_old_documents(case_id)  # data from before an earlier revision: OCR provenance by position, blank pages
            missing = _note_missing(case_id, criteria)
            values = extract.extract_case(case_id)
            store.replace_fields(case_id, [v.to_dict() for v in values])
            index.index_case(case_id)
            results = judge.run_case(case_id, background=background)
            run_fp = (store.get_run(store.latest_run_id(case_id) or "") or {}).get("criteria_fp")
            if run_fp and run_fp != fp:
                # another table was applied (or an item edited) while this case was being read: the run was judged
                # with that table, so the missing papers are that table's too
                now, now_fp = judge._current_table()  # noqa: SLF001
                if now_fp == run_fp:
                    missing = _note_missing(case_id, now)
            store.update_case(case_id, status="ready")
        except Exception:
            # «보완자료 반영이 실패해 …» inside a supplement, «다시 판정이 실패해 …» otherwise (model_queue.note_failure)
            model_queue.note_failure(case_id, store.case_busy(case_id))
            model_queue.resume(case_id)
            raise
    return {"missing": missing, "fields": len(values), "judgments": judge.summarize(results)}


def delete_case(case_id: str) -> bool:
    """Take a case off the list for good: background work for it stops, its rows go (store.delete_case) and so do
    the copies of its papers in the data folder. Opinion files the user exported stay where they are. One case
    operation, so it never runs into a supplement or a re-judgment of the same case."""
    with store.case_operation(case_id, "delete"):
        model_queue.cancel(case_id)
        if not store.delete_case(case_id):
            return False
    shutil.rmtree(get_settings().files_dir / case_id, ignore_errors=True)
    return True


def _same_papers(group: classify.CaseGroup) -> str | None:
    """The id of a case on the list that was made from exactly these files (same contents, nothing more or less,
    supplements not counted), else None: the same bundle put in a second time."""
    shas = {f.sha256 for f in group.files if f.sha256}
    if not shas or len(shas) != len(group.files):
        return None
    for c in store.list_cases():
        if (c.get("case_no") or "") != (group.case_no or ""):
            continue
        first = {d["sha256"] for d in store.list_documents(c["id"], include_superseded=True)
                 if (d.get("version") or 1) == 1}
        if first == shas:
            return c["id"]
    return None


def ingest(paths: list[str | Path], source_name: str, notes: dict[str, Any] | None = None,
           dedupe: bool = False) -> list[str]:
    """Ingest uploaded files or archives. Returns the ids of the cases created.

    A group of files of which the engine could read none is no case: nothing a person can check came in, and a
    case full of «서류 없음» would read as if the applicant had handed in nothing. Its file names go to
    `notes["unread"]`. With `dedupe` (the upload route), a bundle whose files are exactly the papers of a case
    already on the list makes no second case: that case's id is returned and listed in `notes["existing"]`."""
    paths = [Path(p) for p in paths]
    case_ids: list[str] = []
    notes = notes if notes is not None else {}
    with tempfile.TemporaryDirectory(prefix="da_ingest_") as tmp:
        files = classify.unpack(paths, Path(tmp))
        for g in classify.group_cases(files, source_name):
            if dedupe:
                same = _same_papers(g)
                if same:
                    notes.setdefault("existing", []).append(same)
                    if same not in case_ids:
                        case_ids.append(same)
                    continue
            cid = store.create_case(g.case_no, g.title, source_name)
            store.update_case(cid, status="processing")
            store.audit("case.created", cid, cid, actor="system", source=source_name, files=len(g.files))
            for dup in g.duplicates:
                store.audit("file.duplicate_skipped", cid, dup["rel_path"], actor="system", **dup)
            todo = []
            for f in g.files:
                dst = _store_copy(cid, f.path)
                did = store.add_document(
                    cid, filename=f.path.name, rel_path=f.rel_path, stored_path=str(dst),
                    sha256=_sha256(dst), size=dst.stat().st_size, file_type=dst.suffix.lower().lstrip("."),
                )
                todo.append((did, dst))
            _parse_and_store(todo)
            docs = store.list_documents(cid, include_superseded=True)
            if docs and not any(d.get("parse_ok") for d in docs):
                notes.setdefault("unread", []).extend(d["filename"] for d in docs)
                store.audit("case.unreadable_upload", cid, cid, actor="system", files=len(docs))
                delete_case(cid)
                continue
            refresh_case(cid)
            case_ids.append(cid)
    return case_ids


# Explicit revision words at the end of a file name (lead decision J-5, exactly these): the same document revised
# («_수정», «_수정본», «_최종», «_재제출», «_v2» and other «v<number>», «(1)» and other «(<number>)»). Nothing else:
# «보완» (an addendum to a 보완 request is as often a new document), «재발급», «재발행» (a certificate issued again is a
# new record), «final», «ver», «rev», session numbers («1차», «2차»), dates and copies («사본») name another document.
_REVISION_MARK = re.compile(r"[\s_\-.]*(?:[(（]\s*\d+\s*[)）]|수정본|수정|최종|재제출|v\d+)$", re.IGNORECASE)
# A date in a file name, written with separators («2026-1-12», «2026.11.2», «2026년 1월 12일») or as eight digits
# («20260112»): normalised to «2026-01-12» so that two dates never merge (reviewer A 5: «2026-1-12» ≠ «2026-11-2»).
_NAME_DATE = re.compile(r"(?<!\d)(20\d{2})(?:\s*[-_./]\s*|\s*년\s*)(\d{1,2})(?:\s*[-_./]\s*|\s*월\s*)(\d{1,2})"
                        r"(?:\s*일)?(?!\d)|(?<!\d)(20\d{2})(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])(?!\d)")
_NAME_SEP = re.compile(r"[\s_\-.]+")


def _iso(m: re.Match) -> str:
    y, mo, d = (m.group(1), m.group(2), m.group(3)) if m.group(1) else (m.group(4), m.group(5), m.group(6))
    try:
        return date(int(y), int(mo), int(d)).isoformat()
    except ValueError:
        return m.group(0)


def revision_stem(filename: str) -> str:
    """A file name without its extension and its explicit revision words (J-5), lower case, with its dates normalised
    («2026-01-12») and its separators removed except between two digits («1.2» stays «1.2», never «12»): «행사계획서
    _수정본(1).hwpx» gives «행사계획서», while «행사계획서_1차.hwp», «보험증권_2026-1-12.pdf» («보험증권2026-01-12») and
    «보험증권_2026-11-2.pdf» («보험증권2026-11-02») keep their session number and date apart."""
    stem = Path(filename or "").stem.strip()
    while True:
        cut = _REVISION_MARK.sub("", stem)
        if cut == stem or not cut:
            break
        stem = cut
    stem = _NAME_DATE.sub(_iso, stem)
    return _NAME_SEP.sub(lambda m: m.group(0) if (0 < m.start() and m.end() < len(stem)
                                                  and stem[m.start() - 1].isdigit() and stem[m.end()].isdigit())
                         else "", stem).lower()


def add_supplement(case_id: str, paths: list[str | Path], source_name: str) -> list[str]:
    """Add 보완자료 to an existing case. Returns the new document ids. Re-review (compare, re-judge) is up to the
    caller. A new file supersedes only the current document of the same type whose file name is the same once
    explicit revision words are removed (`revision_stem`, J-5); any other file is added beside the documents already
    there (lead decision J-7: no implicit «latest document» replacement; where the old and the new document
    disagree the items hold, the safe direction). Documents read by an earlier version are read again first
    (`reread_old_documents`, J-6): no supersession is decided over a document whose unread state is unknown."""
    paths = [Path(p) for p in paths]
    new_ids: list[str] = []
    with tempfile.TemporaryDirectory(prefix="da_supp_") as tmp:
        files = classify.unpack(paths, Path(tmp))
        todo = []
        for f in files:
            dst = _store_copy(case_id, f.path)
            did = store.add_document(
                case_id, filename=f.path.name, rel_path=f.rel_path, stored_path=str(dst),
                sha256=_sha256(dst), size=dst.stat().st_size, file_type=dst.suffix.lower().lstrip("."), version=2,
            )
            todo.append((did, dst))
            new_ids.append(did)
        _parse_and_store(todo)
    reread_old_documents(case_id)  # J-6: an old document's unread state is known before anything is decided
    current = store.list_documents(case_id)
    for did in new_ids:
        d = store.get_document(did)
        if d["doc_type"] == DocType.OTHER.value:
            continue
        older = [o for o in current if o["doc_type"] == d["doc_type"] and o["id"] not in new_ids]
        explicit = [o for o in older if revision_stem(o["filename"]) == revision_stem(d["filename"])]
        if explicit:
            store.update_document(did, supersedes=explicit[-1]["id"])
    store.audit("case.supplement", case_id, case_id, actor="system", source=source_name, files=len(new_ids))
    return new_ids
