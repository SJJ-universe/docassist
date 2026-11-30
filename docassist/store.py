"""SQLite store: one file holds cases, parsed text, judgments, opinions and the audit log.

Modules add their own tables through `register_schema` so schema ownership stays
with the module (see docs/ARCHITECTURE.md). Text in `blocks.text` is already masked
(personal data hidden) before it is written; originals stay only in the stored file.

One mutation at a time per case (`case_operation`): a supplement, a document type change, a re-judgment and a
reviewer override never run side by side on the same case. Operations wait for each other; an override does not
wait but is refused while an operation runs. While one runs, `case_busy` says so (the confirm gate's «busy»).
Never enter `case_operation` while holding `_lock` (lock order: case operation first, then the store lock).

Audit records hold ids, revisions, verdict transitions, counts and reason codes only, by an allowlist of fields and
value shapes per action (AUDIT_FIELDS), each value checked against its vocabulary or format: a record
is sanitised when it is written, when it is listed, and once per data folder (`_scrub_audit`, version 5 since an earlier revision:
folders marked with an earlier version run it again), after the schema step, in batches with a transaction each;
records whose detail cannot be read, is too large or nested too deep become coded markers, and a damaged audit table
never stops the start.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from .config import get_settings
from .models import (CHANGE_CODES, EXCEPTION_CODES, GUARDS, MODEL_STATES, NET_KINDS, NET_SOURCES, OPINION_KINDS,
                     PACK_CHANGES, PACK_ITEM_FIELDS, PAIR_REFUSALS, PRACTICE_SOURCE_PREFIX, REFUSAL_CODES,
                     REREAD_CODES, DocType, Verdict)

_log = logging.getLogger(__name__)

CORE_SCHEMA = """
CREATE TABLE IF NOT EXISTS cases (
    id TEXT PRIMARY KEY,
    case_no TEXT,
    title TEXT,
    case_kind TEXT,               -- criteria set key, e.g. example_event
    status TEXT DEFAULT 'new',        -- new | processing | ready | confirmed | error
    source TEXT,                      -- original upload / folder name
    meta_json TEXT DEFAULT '{}',      -- missing_docs, classify notes, etc.
    created_at REAL,
    updated_at REAL,
    input_rev INTEGER DEFAULT 0       -- bumped on every document, extraction or re-judgment change (bump_input_rev)
);
CREATE TABLE IF NOT EXISTS documents (
    id TEXT PRIMARY KEY,
    case_id TEXT REFERENCES cases(id),
    filename TEXT,
    rel_path TEXT,
    stored_path TEXT,
    sha256 TEXT,
    size INTEGER,
    file_type TEXT,
    doc_type TEXT DEFAULT 'other',
    doc_type_conf REAL,
    doc_type_method TEXT,             -- rule | model | manual
    page_count INTEGER,
    parse_ok INTEGER,
    parse_error TEXT,
    version INTEGER DEFAULT 1,        -- 2+ = supplement (보완자료)
    supersedes TEXT,                  -- document id this one replaces
    created_at REAL,
    parts_json TEXT,                  -- several document types in one file: [{page, doc_type, title}]
    parse_rev INTEGER,                -- how the text was read (pipeline.PARSE_REV); NULL = before value-level OCR
    blank_pages TEXT,                 -- JSON [page, ...]: pages with nothing on them (not unread image content)
    ocr_unplaced TEXT,                -- JSON [page, ...]: pages holding an OCR line placed in no block 
    unread_json TEXT,                 -- JSON {doc: [codes], pages: {page: [codes]}}: content the engine saw but did
                                      -- not read into text (kordoc_bridge.unread_state)
    reread_error TEXT,                -- code: reading the stored copy again failed (missing_file | parse_failed |
                                      -- engine_failed); the document's OCR provenance is then unverified
    verified_by TEXT,                 -- the reviewer resolved an unverified document (compared it with the original)
    verified_at REAL
);
CREATE TABLE IF NOT EXISTS blocks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    doc_id TEXT REFERENCES documents(id),
    page INTEGER,
    seq INTEGER,
    kind TEXT,
    text TEXT,                        -- masked text (safe to index and show)
    table_json TEXT,
    bbox_json TEXT,                   -- {x, y, width, height} when the engine reports it
    styled INTEGER DEFAULT 1,         -- 0 = text recognised from a scanned area (OCR)
    ocr_conf REAL,                    -- mean OCR confidence of such blocks
    ocr_spans TEXT                    -- JSON [[start, end], ...]: parts of a mostly typed block read by OCR
);
CREATE INDEX IF NOT EXISTS ix_blocks_doc ON blocks(doc_id, page, seq);
CREATE TABLE IF NOT EXISTS fields (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id TEXT,
    key TEXT,
    value TEXT,
    raw TEXT,
    doc_id TEXT,
    page INTEGER,
    block_id INTEGER,
    snippet TEXT,
    confidence REAL,
    method TEXT,
    created_at REAL,
    ocr INTEGER DEFAULT 0             -- 1 = read from text recognised from a scan or photo
);
CREATE INDEX IF NOT EXISTS ix_fields_case ON fields(case_id, key);
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    case_id TEXT,
    kind TEXT,                        -- ingest | judge | supplement
    status TEXT,                      -- running | done | error
    detail TEXT,
    started_at REAL,
    finished_at REAL,
    input_rev INTEGER,                -- judge runs: the case's input revision the run was made for
    app_version TEXT,                 -- judge runs: the program version that made it
    criteria_fp TEXT                  -- judge runs: criteria table id|version|file hash (judge.criteria_fingerprint)
);
CREATE TABLE IF NOT EXISTS judgments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id TEXT,
    run_id TEXT,
    item_id TEXT,
    payload_json TEXT,                -- Judgment.to_dict()
    override_json TEXT,               -- reviewer override {verdict, note, actor, ts}
    created_at REAL
);
CREATE INDEX IF NOT EXISTS ix_judgments_case ON judgments(case_id, run_id);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL,
    actor TEXT,
    action TEXT,
    case_id TEXT,
    target TEXT,
    detail_json TEXT
);
CREATE TABLE IF NOT EXISTS store_meta (
    key TEXT PRIMARY KEY,
    value TEXT
);
"""

_extra_schemas: list[str] = []
_extra_columns: dict[str, list[tuple[str, str]]] = {}
_lock = threading.RLock()


# ---- one mutation at a time per case ----------------------------------------------------------------------

class CaseBusy(RuntimeError):
    """Another operation is changing the case right now (`kind` names it)."""

    def __init__(self, kind: str) -> None:
        super().__init__(kind)
        self.kind = kind


_case_locks: dict[str, threading.RLock] = {}
_case_ops: dict[str, list[str]] = {}   # case id -> operations in progress (outermost first)
_case_guard = threading.Lock()


@contextmanager
def case_operation(case_id: str, kind: str, wait: bool = True) -> Iterator[None]:
    """Run a mutation of the case alone: supplements, document type changes, re-judgments (wait=True: queue
    behind the running one) and reviewer overrides (wait=False: CaseBusy at once while another runs). Re-entrant
    in one thread (a supplement re-judges inside its own operation)."""
    with _case_guard:
        lock = _case_locks.setdefault(case_id, threading.RLock())
    if not lock.acquire(blocking=wait):
        raise CaseBusy(case_busy(case_id) or kind)
    try:
        with _lock:  # the confirm gate reads the flag under the store lock
            _case_ops.setdefault(case_id, []).append(kind)
        yield
    finally:
        with _lock:
            ops = _case_ops.get(case_id) or []
            if ops:
                ops.pop()
            if not ops:
                _case_ops.pop(case_id, None)
        lock.release()


def case_busy(case_id: str) -> str | None:
    """The operation changing the case right now (its outermost kind), or None."""
    ops = _case_ops.get(case_id)
    return ops[0] if ops else None


def register_schema(sql: str) -> None:
    """Modules call this at import time to add their own tables."""
    if sql not in _extra_schemas:
        _extra_schemas.append(sql)


def register_columns(table: str, columns: tuple[tuple[str, str], ...]) -> None:
    """Columns a module added to its own table after data folders were created (added by init_db)."""
    cols = _extra_columns.setdefault(table, [])
    for col in columns:
        if col not in cols:
            cols.append(col)


def _db_path() -> Path:
    return get_settings().db_path


@contextmanager
def connect() -> Iterator[sqlite3.Connection]:
    with _lock:
        conn = sqlite3.connect(_db_path(), timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()


def init_db() -> None:
    """Create or upgrade the data folder's tables, then (in its own transactions, never stopping the start)
    rewrite old narrative audit records to codes (`_scrub_audit`)."""
    s = get_settings()
    s.ensure_dirs()
    with connect() as c:
        c.execute("PRAGMA journal_mode=WAL")
        c.executescript(CORE_SCHEMA)
        _migrate(c, _ADDED_COLUMNS)
        for sql in _extra_schemas:
            c.executescript(sql)
        _migrate(c, _extra_columns)
    _scrub_audit()


_ADDED_COLUMNS = {
    "cases": (("input_rev", "INTEGER DEFAULT 0"),),
    "blocks": (("styled", "INTEGER DEFAULT 1"), ("ocr_conf", "REAL"), ("ocr_spans", "TEXT")),
    "fields": (("ocr", "INTEGER DEFAULT 0"),),
    "documents": (("parts_json", "TEXT"), ("parse_rev", "INTEGER"), ("blank_pages", "TEXT"),
                  ("reread_error", "TEXT"), ("verified_by", "TEXT"), ("verified_at", "REAL"),
                  ("ocr_unplaced", "TEXT"), ("unread_json", "TEXT")),
    "runs": (("input_rev", "INTEGER"), ("app_version", "TEXT"), ("criteria_fp", "TEXT")),
}

# ---- audit records: an allowlist per action, values checked against their vocabularies ----------
#
# Every audit action lists the fields it may carry and what each value may be: a member of its finite vocabulary
# (verdicts, guards, document types, refusal and blocker codes, change reasons, re-read codes, model states, offline
# guard kinds: models.py), an id in its own format (a case «c_», document «d_», run «r_», autofill batch «af_» and
# twelve hex digits; a field map name), an exception class name (J-9: an ASCII «…Error» or «…Exception» name or a
# known one, models.EXCEPTION_CODES), a count, a boolean, a hash, a time stamp or a code location (ASCII identifiers),
# a file name (a name whose extension starts with a letter: «… 2026.10» is none) or, for a source, a file name with
# «… 외 N개» or a practice-case label («가상 사례 · <bundle>.zip»), a person's name (at most 20 letters and spaces, no
# sentence punctuation), and small records of those. Anything else (an unknown field, a value outside its vocabulary
# or format: a note, a
# heading, exception text, a code-shaped word such as «ParticipantHasRareCondition» where a verdict belongs) is dropped and
# the record is marked `migrated: scrubbed`; a note on a reviewer's decision leaves `has_note`, and a small nested
# record keeps the fields of its shape (an override inside a drop record keeps its verdict). A record whose detail
# cannot be read, is not an object, is larger than AUDIT_MAX_BYTES or nested deeper than AUDIT_MAX_DEPTH becomes a
# coded marker (`migrated`: unreadable | nonconforming | too_large | too_deep), and so does a record of an action this
# version does not know (unknown_action). The same sanitiser runs when a record is written, when the data folder is
# migrated (`_scrub_audit`) and when records are listed (`list_audit`), so no narrative text from any version reaches
# the screen.
_HASH_RE = re.compile(r"^[0-9a-fA-F]{8,128}$")
_CONTROL_RE = re.compile("[\x00-\x1f\x7f\u2028\u2029]")
_IDS = {"case": re.compile(r"^c_[0-9a-f]{12}$"), "doc": re.compile(r"^d_[0-9a-f]{12}$"),
        "run": re.compile(r"^r_[0-9a-f]{12}$"), "batch": re.compile(r"^af_[0-9a-f]{12}$")}
_FIELDMAP_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
# an exception class name (type(e).__name__, an earlier revision J-9): an ASCII class-name word ending in «Error» or «Exception»;
# the known names that end otherwise are models.EXCEPTION_CODES (`_exception`)
_EXCEPTION_RE = re.compile(r"^[A-Z][A-Za-z]+(?:Error|Exception)$")
_WIN_NAME = r'[^\x00-\x1f\\/:*?"<>|]'
_EXT = r"\.[A-Za-z][A-Za-z0-9]{0,5}"   # a file extension starts with a letter («.hwpx», «.7z» no; «2026.10» is no file)
_FILE_RE = re.compile(rf"^{_WIN_NAME}{{1,160}}{_EXT}$")
_REL_PATH_RE = re.compile(rf"^(?:{_WIN_NAME}{{1,120}}/){{0,8}}{_WIN_NAME}{{1,160}}{_EXT}$")
# a source (J-9): an uploaded or ingested file name («… 외 N개» for several), or a practice case's fixed label
# («가상 사례 · 제출서류_2026-0731.zip», models.PRACTICE_SOURCE_PREFIX); a folder or a sentence is no source
_SOURCE_RE = re.compile(rf"^(?:{re.escape(PRACTICE_SOURCE_PREFIX)})?{_WIN_NAME}{{1,160}}{_EXT}(?: 외 \d{{1,4}}개)?$")
# a code location (netguard's caller «module:qualname»): ASCII identifiers only (J-9)
_CALLER_RE = re.compile(r"^(?:[A-Za-z_][A-Za-z0-9_.]{0,120}:[A-Za-z0-9_.<>]{1,120})?$")
_TIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")
# a person's name (eval.reviewer): at most 20 letters, spaces and middle dots, no sentence punctuation (J-9)
_PERSON_RE = re.compile(r"^[가-힣A-Za-z][가-힣A-Za-z ·]{0,19}$")
# a criteria pack: its id «pk_» + twelve hex digits, or «builtin» (the table without a pack); an item id of a
# criteria table («A-01», «A-12»), or empty for a change of the whole pack
_PACK_RE = re.compile(r"^(?:pk_[0-9a-f]{12}|builtin)$")
_PACK_ITEM_RE = re.compile(r"^(?:[A-Za-z0-9][A-Za-z0-9_-]{0,15})?$")
AUDIT_MAX_BYTES = 16_384
AUDIT_MAX_DEPTH = 4
MIGRATED = frozenset({"unreadable", "nonconforming", "scrubbed", "unknown_action", "too_large", "too_deep"})


class _OneOf:
    """A value of a finite vocabulary (the static test reads `values`)."""

    def __init__(self, values: frozenset[str] | set[str]) -> None:
        self.values = frozenset(values)

    def __call__(self, v: Any) -> bool:
        return isinstance(v, str) and v in self.values


class _Pattern:
    """A string in a format (`pattern`)."""

    def __init__(self, pattern: re.Pattern) -> None:
        self.pattern = pattern

    def __call__(self, v: Any) -> bool:
        return isinstance(v, str) and len(v) <= 400 and not _CONTROL_RE.search(v) and bool(self.pattern.match(v))


class _Optional:
    """None, or a value of `shape`."""

    def __init__(self, shape: Any) -> None:
        self.shape = shape

    def __call__(self, v: Any) -> bool:
        return v is None or self.shape(v)


def _int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _bool(v: Any) -> bool:
    return isinstance(v, bool)


def _hash(v: Any) -> bool:
    return isinstance(v, str) and bool(_HASH_RE.match(v))


def _person_or_empty(v: Any) -> bool:
    return v == "" or _PERSON(v)


def _exception(v: Any) -> bool:
    """An exception class name (J-9): an ASCII «…Error» or «…Exception» class name, or a known name that ends
    otherwise (models.EXCEPTION_CODES)."""
    return isinstance(v, str) and (v in EXCEPTION_CODES or bool(_EXCEPTION_RE.match(v)))


_VERDICT = _OneOf({v.value for v in Verdict})
_GUARD = _OneOf(GUARDS)
_DOC_TYPE = _OneOf({d.value for d in DocType})
_CHANGE = _OneOf(CHANGE_CODES)
_REFUSAL = _OneOf(REFUSAL_CODES)
_REREAD = _OneOf(REREAD_CODES)
_MODEL_STATE = _OneOf(MODEL_STATES)
_PAIR_REFUSAL = _OneOf(PAIR_REFUSALS)
_OPINION_KIND = _OneOf(OPINION_KINDS)
_NET_KIND = _OneOf(NET_KINDS)
_NET_SOURCE = _OneOf(NET_SOURCES)
_ACTOR = _OneOf({"system", "reviewer", "extension"})
_DOC_ID = _Pattern(_IDS["doc"])
_RUN_ID = _Pattern(_IDS["run"])
_BATCH_ID = _Pattern(_IDS["batch"])
_FIELDMAP = _Pattern(_FIELDMAP_RE)
_EXCEPTION = _exception
_FILE = _Pattern(_FILE_RE)
_REL_PATH = _Pattern(_REL_PATH_RE)
_SOURCE = _Pattern(_SOURCE_RE)
_CALLER = _Pattern(_CALLER_RE)
_TIME = _Pattern(_TIME_RE)
_PERSON = _Pattern(_PERSON_RE)
_PACK = _Pattern(_PACK_RE)
_PACK_ITEM = _Pattern(_PACK_ITEM_RE)
_PACK_CHANGE = _OneOf(PACK_CHANGES)
_PACK_FIELD = _OneOf(PACK_ITEM_FIELDS)


class _Record:
    """The shape of a small nested record. Called, it accepts a record exactly of its shape; `_fit` cleans one
    (an override inside a drop record keeps its verdict and loses its note)."""

    def __init__(self, fields: dict[str, Any]) -> None:
        self.fields = fields

    def __call__(self, v: Any) -> bool:
        return isinstance(v, dict) and set(v) <= set(self.fields) and all(self.fields[k](x) for k, x in v.items())


class _ListOf:
    """The shape of a list of at most `limit` values of one shape; a list of records is cleaned record by record."""

    def __init__(self, shape: Any, limit: int) -> None:
        self.shape, self.limit = shape, limit

    def __call__(self, v: Any) -> bool:
        return isinstance(v, list) and len(v) <= self.limit and all(self.shape(x) for x in v)


def _list(shape: Any, limit: int = 1000) -> _ListOf:
    return _ListOf(shape, limit)


def _record(**fields: Any) -> _Record:
    return _Record(fields)


def _fit(shape: Any, v: Any) -> tuple[bool, Any, bool]:
    """(kept, value, lost): a value as its shape permits it. A nested record keeps the fields of their shape (lost
    says something was dropped), a list of records keeps its records cleaned the same way; any other value is
    kept whole or dropped whole. Never raises for a value it cannot judge (it is dropped)."""
    if isinstance(shape, _Record) and isinstance(v, dict):
        out: dict[str, Any] = {}
        lost = False
        for k, x in v.items():
            sub = shape.fields.get(k) if isinstance(k, str) else None
            ok, val, sub_lost = _fit(sub, x) if sub is not None else (False, None, True)
            if ok:
                out[k] = val
            lost = lost or sub_lost
        return True, out, lost
    if (isinstance(shape, _ListOf) and isinstance(shape.shape, _Record) and isinstance(v, list)
            and len(v) <= shape.limit and all(isinstance(x, dict) for x in v)):
        fitted = [_fit(shape.shape, x) for x in v]
        return True, [val for _, val, _ in fitted], any(lost for _, _, lost in fitted)
    try:
        ok = bool(shape is not None and shape(v))
    except (RecursionError, ValueError, TypeError):
        ok = False
    return ok, (v if ok else None), not ok


_REFUSED = {"reasons": _list(_REFUSAL, 32)}
AUDIT_FIELDS: dict[str, dict[str, Any]] = {
    "app.first_use": {"seen": _bool},
    "app.quit": {},
    "autofill.fill": {"batch": _BATCH_ID, "fieldmap": _Optional(_FIELDMAP), "entries": _int, "filled": _int,
                      "flag": _int, "empty": _int, "no_attachment": _int, "refused": _int},
    "autofill.match": {"fieldmap": _Optional(_FIELDMAP), "filled": _int, "flag": _int, "empty": _int,
                       "no_attachment": _int, "total": _int, "protected": _int},
    "autofill.pair_code": {"ttl": _num},
    "autofill.pair_refused": {"reason": _PAIR_REFUSAL},
    "autofill.paired": {},
    "case.created": {"source": _SOURCE, "files": _int},
    "case.deleted": {"documents": _int},
    "case.rejudge": {},
    "case.supplement": {"source": _SOURCE, "files": _int},
    "case.unreadable_upload": {"files": _int},
    "doc.doctype": {"previous": _Optional(_DOC_TYPE), "doc_type": _DOC_TYPE, "filename": _FILE},
    "doc.merged_file": {"filename": _FILE, "parts": _list(_record(page=_int, doc_type=_DOC_TYPE), 200)},
    "doc.parsed": {"ok": _bool, "pages": _int, "masked": _int, "doc_type": _DOC_TYPE},
    "doc.provenance_verified": {"docs": _list(_DOC_ID)},
    "doc.reread": {"pages": _int},
    "doc.reread_failed": {"code": _REREAD, "docs": _list(_DOC_ID), "files": _list(_FILE), "kind": _EXCEPTION},
    "doc.verify_refused": _REFUSED,
    "error": {"kind": _EXCEPTION},
    "eval.reviewer": {"name": _person_or_empty},
    "file.duplicate_skipped": {"rel_path": _REL_PATH, "same_as": _REL_PATH, "sha256": _hash},
    "inbox.empty": {},
    "inbox.error": {"kind": _EXCEPTION},
    "inbox.ingested": {"files": _list(_FILE)},
    "judge.background_done": {"items": _int, "seconds": _num},
    "judge.background_error": {"kind": _EXCEPTION},
    "judge.background_outdated": {"items": _int},
    "judge.item_error": {"kind": _EXCEPTION},
    "judge.run_superseded": {"input_rev": _int},
    "judgment.override": {"judgment_id": _int, "verdict": _VERDICT, "machine_verdict": _Optional(_VERDICT),
                          "previous": _Optional(_VERDICT), "guard": _Optional(_GUARD)},
    "judgment.override_cleared": {"judgment_id": _int, "machine_verdict": _Optional(_VERDICT),
                                  "previous": _Optional(_VERDICT)},
    "judgment.override_dropped": {"old_machine": _Optional(_VERDICT), "new_machine": _Optional(_VERDICT),
                                  "override": _record(verdict=_Optional(_VERDICT)), "changed": _list(_CHANGE, 32),
                                  "actor": _ACTOR},
    "model.start": {"state": _MODEL_STATE},
    "model.stop": {},
    "net.blocked": {"kind": _NET_KIND, "source": _NET_SOURCE, "caller": _CALLER, "at": _TIME},
    "net.probe": {"ok": _bool, "attempts": _int, "blocked": _int},
    "opinion.ack_refused": _REFUSED,
    "opinion.acknowledged": {"base": _int, "items": _int, "input_rev": _int},
    "opinion.confirm_refused": _REFUSED,
    "opinion.confirmed": {"items": _int, "input_rev": _int, "run_id": _Optional(_RUN_ID), "stale": _bool},
    "opinion.draft_refused": _REFUSED,
    "opinion.drafted": {"kind": _OPINION_KIND, "items": _int, "input_rev": _int},
    "opinion.edit_refused": _REFUSED,
    "opinion.edited": {"base": _int, "items": _int, "changed": _int, "input_rev": _int},
    "opinion.exported": {"files": _list(_FILE, 8), "errors": _int},
    # criteria packs: ids, codes and counts only, never standards text
    "pack.applied": {"pack": _PACK, "previous": _PACK, "outdated": _int, "unreviewed": _int},
    "pack.created": {"pack": _PACK, "items": _int, "sources": _int, "problems": _int},
    "pack.deleted": {"pack": _PACK},
    "pack.item_changed": {"pack": _PACK, "item": _PACK_ITEM, "change": _PACK_CHANGE,
                          "fields": _list(_PACK_FIELD, 16), "items": _int},
    "supplement.failed": {"source": _SOURCE, "kind": _EXCEPTION},
    "supplement.reviewed": {"source": _SOURCE, "files": _int, "resolved": _int, "still_open": _int, "new": _int,
                            "missing_resolved": _int, "opinion_version": _Optional(_int)},
}
# fields every record may carry: the migration marker and the trace of a dropped note
_ANY_ACTION = {"migrated": _OneOf(MIGRATED), "has_note": _bool}
AUDIT_SCRUB = "audit_scrub_v5"      # version 5: name fields by J-9 (sources, callers, exception names,
                                    # file extensions, person names); folders marked v1-v4 run it again
AUDIT_SCRUB_BATCH = 500             # records per transaction: bounded memory and short write locks at start-up
UNREADABLE_AUDIT = {"migrated": "unreadable"}       # what a record whose detail could not be read becomes
NONCONFORMING_AUDIT = {"migrated": "nonconforming"}  # ... and one whose detail is not a record (an object)


def _depth(v: Any, limit: int) -> int:
    """Nesting depth of a parsed JSON value, counted without recursion; stops once it passes `limit`."""
    deepest, stack = 0, [(v, 1)]
    while stack:
        x, d = stack.pop()
        if isinstance(x, (dict, list)):
            deepest = max(deepest, d)
            if deepest > limit:
                return deepest
            stack.extend((y, d + 1) for y in (x.values() if isinstance(x, dict) else x))
    return deepest


def _parse_detail(raw: Any) -> Any:
    """A stored detail parsed within the limits: too large, unreadable (also too deep for the parser) or nested
    deeper than AUDIT_MAX_DEPTH give a coded marker, never their text."""
    if raw is None:
        return {}
    if not isinstance(raw, (str, bytes, bytearray)):
        return dict(UNREADABLE_AUDIT)
    if len(raw) > AUDIT_MAX_BYTES:
        return {"migrated": "too_large"}
    try:
        detail = json.loads(raw or "{}")
    except (TypeError, ValueError, RecursionError):
        return dict(UNREADABLE_AUDIT)
    if _depth(detail, AUDIT_MAX_DEPTH) > AUDIT_MAX_DEPTH:
        return {"migrated": "too_deep"}
    return detail


def sanitise_audit(action: str, detail: Any) -> dict[str, Any]:
    """A detail as the allowlist of its action permits it (see above). Idempotent: a sanitised record passes
    unchanged."""
    if not isinstance(detail, dict):
        return dict(NONCONFORMING_AUDIT)
    allowed = AUDIT_FIELDS.get(action)
    if allowed is None:
        return {"migrated": "unknown_action"}
    out: dict[str, Any] = {}
    dropped = False
    for k, v in detail.items():
        shape = (allowed.get(k) or _ANY_ACTION.get(k)) if isinstance(k, str) else None
        ok, val, lost = _fit(shape, v)
        dropped = dropped or lost
        if ok:
            out[k] = val
        elif k in ("note", "notes") and v:
            out["has_note"] = True  # the reviewer wrote a note: kept as a fact, never its text
    if dropped:
        out["migrated"] = "scrubbed"
    return out


def _audit_detail(action: str, raw: Any) -> dict[str, Any]:
    """A stored audit detail as it may be shown: parsed within the limits, then sanitised (never raises)."""
    try:
        detail = _parse_detail(raw)
        if isinstance(detail, dict) and detail.get("migrated") in MIGRATED and len(detail) == 1:
            return dict(detail)
        return sanitise_audit(action, detail)
    except Exception:  # noqa: BLE001 - a stored row must never stop the screen
        return dict(UNREADABLE_AUDIT)


def _scrubbed(action: str, raw: Any) -> dict[str, Any] | None:
    """The detail a stored record must be rewritten to, or None when it already conforms."""
    clean = _audit_detail(action, raw)
    try:
        current = json.loads(raw) if isinstance(raw, str) else None
    except (TypeError, ValueError, RecursionError):
        current = None
    return None if clean == current else clean


def _scrub_audit() -> int:
    """Once per data folder and scrub version, after the schema step: rewrite every audit record to what the
    allowlist of its action permits (`_audit_detail`: unreadable, too large, too deep or nonconforming details
    become coded markers). Works in batches of AUDIT_SCRUB_BATCH records, one transaction each. A damaged audit table
    (sqlite3.DatabaseError) or a record the sanitiser cannot handle stops the scrub, never the program: the error type
    is logged, the batches done so far stay done, and the scrub runs again at the next start (the version mark is
    written only after the last record). Returns how many records it rewrote."""
    n = 0
    try:
        with connect() as c:
            if c.execute("SELECT value FROM store_meta WHERE key=?", (AUDIT_SCRUB,)).fetchone():
                return 0
        last = 0
        while True:
            with connect() as c:  # one transaction per batch
                batch = c.execute("SELECT id, action, detail_json FROM audit WHERE id>? ORDER BY id LIMIT ?",
                                  (last, AUDIT_SCRUB_BATCH)).fetchall()
                for r in batch:
                    clean = _scrubbed(str(r["action"] or ""), r["detail_json"])
                    if clean is not None:
                        c.execute("UPDATE audit SET detail_json=? WHERE id=?",
                                  (json.dumps(clean, ensure_ascii=False), r["id"]))
                        n += 1
            if len(batch) < AUDIT_SCRUB_BATCH:
                break
            last = batch[-1]["id"]
        with connect() as c:
            c.execute("INSERT OR REPLACE INTO store_meta(key, value) VALUES (?, ?)",
                      (AUDIT_SCRUB, str(int(time.time()))))
    except (sqlite3.DatabaseError, RecursionError, ValueError, MemoryError) as e:
        _log.warning("audit scrub stopped (%s); it runs again at the next start", type(e).__name__)
    return n


def _migrate(c: sqlite3.Connection, added_columns: dict[str, Any]) -> None:
    """Add columns introduced after a data folder was created (CREATE IF NOT EXISTS keeps old tables). A run
    written before an earlier revision keeps NULL in its new columns, which judge.freshness reads as «judged by an older
    version»: such a case is judged again before its opinion can be confirmed."""
    for table, added in added_columns.items():
        cols = {r["name"] for r in c.execute(f"PRAGMA table_info({table})")}
        if not cols:  # the table does not exist (yet)
            continue
        for name, decl in added:
            if name not in cols:
                c.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")


def new_id(prefix: str = "") -> str:
    return prefix + uuid.uuid4().hex[:12]


def now() -> float:
    return time.time()


def rows(sql: str, params: tuple | dict = ()) -> list[dict[str, Any]]:
    with connect() as c:
        return [dict(r) for r in c.execute(sql, params).fetchall()]


def row(sql: str, params: tuple | dict = ()) -> dict[str, Any] | None:
    with connect() as c:
        r = c.execute(sql, params).fetchone()
        return dict(r) if r else None


def execute(sql: str, params: tuple | dict = ()) -> int:
    with connect() as c:
        cur = c.execute(sql, params)
        return cur.lastrowid


# ---- cases -------------------------------------------------------------------

def create_case(case_no: str, title: str, source: str, case_kind: str = "example_event") -> str:
    cid = new_id("c_")
    t = now()
    execute(
        "INSERT INTO cases(id, case_no, title, case_kind, status, source, meta_json, created_at, updated_at)"
        " VALUES (?,?,?,?,?,?,?,?,?)",
        (cid, case_no, title, case_kind, "new", source, "{}", t, t),
    )
    return cid


def get_case(case_id: str) -> dict[str, Any] | None:
    r = row("SELECT * FROM cases WHERE id=?", (case_id,))
    if r:
        r["meta"] = json.loads(r.pop("meta_json") or "{}")
    return r


def list_cases() -> list[dict[str, Any]]:
    out = rows(
        "SELECT c.*, (SELECT COUNT(*) FROM documents d WHERE d.case_id=c.id) AS doc_count"
        " FROM cases c ORDER BY c.created_at DESC"
    )
    for r in out:
        r["meta"] = json.loads(r.pop("meta_json") or "{}")
    return out


def update_case(case_id: str, **cols: Any) -> None:
    if "meta" in cols:
        cols["meta_json"] = json.dumps(cols.pop("meta"), ensure_ascii=False)
    cols["updated_at"] = now()
    sets = ", ".join(f"{k}=?" for k in cols)
    execute(f"UPDATE cases SET {sets} WHERE id=?", (*cols.values(), case_id))


def merge_case_meta(case_id: str, **meta: Any) -> None:
    case = get_case(case_id)
    if case is None:
        return
    m = case["meta"]
    m.update(meta)
    update_case(case_id, meta=m)


def bump_input_rev(case_id: str | None) -> int:
    """The case's input changed or is about to change (a document added, replaced, re-typed or re-read, values
    extracted again, a re-judgment started). A judgment run records the revision it was made for
    (start_run), so a run made before the change no longer confirms an opinion (judge.freshness).
    Returns the new revision (0 when the case does not exist)."""
    if not case_id:
        return 0
    with connect() as c:
        c.execute("UPDATE cases SET input_rev=COALESCE(input_rev, 0) + 1 WHERE id=?", (case_id,))
        r = c.execute("SELECT input_rev FROM cases WHERE id=?", (case_id,)).fetchone()
    return int(r["input_rev"]) if r else 0


def input_rev(case_id: str) -> int:
    r = row("SELECT input_rev FROM cases WHERE id=?", (case_id,))
    return int((r or {}).get("input_rev") or 0)


def _case_of_doc(doc_id: str) -> str | None:
    r = row("SELECT case_id FROM documents WHERE id=?", (doc_id,))
    return r["case_id"] if r else None


# ---- documents & blocks ------------------------------------------------------

def add_document(case_id: str, **cols: Any) -> str:
    did = cols.pop("id", None) or new_id("d_")
    cols.update(id=did, case_id=case_id, created_at=now())
    keys = ", ".join(cols)
    marks = ", ".join("?" for _ in cols)
    execute(f"INSERT INTO documents({keys}) VALUES ({marks})", tuple(cols.values()))
    bump_input_rev(case_id)
    return did


def update_document(doc_id: str, **cols: Any) -> None:
    sets = ", ".join(f"{k}=?" for k in cols)
    execute(f"UPDATE documents SET {sets} WHERE id=?", (*cols.values(), doc_id))
    bump_input_rev(_case_of_doc(doc_id))


def get_document(doc_id: str) -> dict[str, Any] | None:
    return row("SELECT * FROM documents WHERE id=?", (doc_id,))


def list_documents(case_id: str, include_superseded: bool = False) -> list[dict[str, Any]]:
    docs = rows("SELECT * FROM documents WHERE case_id=? ORDER BY version, filename", (case_id,))
    if include_superseded:
        return docs
    replaced = {d["supersedes"] for d in docs if d["supersedes"]}
    return [d for d in docs if d["id"] not in replaced]


def replace_blocks(doc_id: str, blocks: list[dict[str, Any]]) -> None:
    """blocks: [{page, seq, kind, text, table, bbox, styled, ocr_conf, ocr_spans}] with text already masked
    (masking keeps every character position, so OCR spans computed on the original text still apply)."""
    with connect() as c:
        c.execute("DELETE FROM blocks WHERE doc_id=?", (doc_id,))
        c.executemany(
            "INSERT INTO blocks(doc_id, page, seq, kind, text, table_json, bbox_json, styled, ocr_conf, ocr_spans)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)",
            [
                (
                    doc_id,
                    b["page"],
                    b["seq"],
                    b["kind"],
                    b["text"],
                    json.dumps(b["table"], ensure_ascii=False) if b.get("table") is not None else None,
                    json.dumps(b["bbox"]) if b.get("bbox") else None,
                    0 if b.get("styled") is False else 1,
                    b.get("ocr_conf"),
                    json.dumps(b["ocr_spans"]) if b.get("ocr_spans") else None,
                )
                for b in blocks
            ],
        )
    bump_input_rev(_case_of_doc(doc_id))


def _block_row(b: dict[str, Any]) -> dict[str, Any]:
    tj = b.pop("table_json")
    b["table"] = json.loads(tj) if tj else None
    bj = b.pop("bbox_json", None)
    b["bbox"] = json.loads(bj) if bj else None
    sj = b.get("ocr_spans")
    b["ocr_spans"] = json.loads(sj) if sj else None
    return b


def list_blocks(doc_id: str, page: int | None = None) -> list[dict[str, Any]]:
    if page is None:
        out = rows("SELECT * FROM blocks WHERE doc_id=? ORDER BY page, seq", (doc_id,))
    else:
        out = rows("SELECT * FROM blocks WHERE doc_id=? AND page=? ORDER BY seq", (doc_id, page))
    return [_block_row(b) for b in out]


def case_blocks(case_id: str) -> list[dict[str, Any]]:
    """All blocks of the current (non-superseded) documents of a case, with doc info."""
    docs = {d["id"]: d for d in list_documents(case_id)}
    if not docs:
        return []
    marks = ",".join("?" for _ in docs)
    out = rows(
        f"SELECT * FROM blocks WHERE doc_id IN ({marks}) ORDER BY doc_id, page, seq", tuple(docs)
    )
    for b in out:
        d = docs[b["doc_id"]]
        b["filename"] = d["filename"]
        b["doc_type"] = d["doc_type"]
        _block_row(b)
    return out


# ---- fields ------------------------------------------------------------------

def replace_fields(case_id: str, values: list[dict[str, Any]]) -> None:
    t = now()
    bump_input_rev(case_id)
    with connect() as c:
        c.execute("DELETE FROM fields WHERE case_id=?", (case_id,))
        c.executemany(
            "INSERT INTO fields(case_id, key, value, raw, doc_id, page, block_id, snippet, confidence, method, created_at,"
            " ocr) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            [
                (
                    case_id, v["key"], v["value"], v.get("raw", v["value"]), v["doc_id"], v["page"],
                    v.get("block_id"), v.get("snippet", ""), v.get("confidence", 1.0), v.get("method", "rule"), t,
                    1 if v.get("ocr") else 0,
                )
                for v in values
            ],
        )


def list_fields(case_id: str) -> list[dict[str, Any]]:
    return rows(
        "SELECT f.*, d.filename, d.doc_type FROM fields f LEFT JOIN documents d ON d.id=f.doc_id"
        " WHERE f.case_id=? ORDER BY f.key, f.confidence DESC",
        (case_id,),
    )


# ---- runs & judgments --------------------------------------------------------

def start_run(case_id: str, kind: str, input_rev: int | None = None, app_version: str | None = None,
              criteria_fp: str | None = None) -> str:
    """A judge run records what it was made for (judge.begin_run fills these); a run without them reads as
    made by an older version (judge.freshness)."""
    rid = new_id("r_")
    execute(
        "INSERT INTO runs(id, case_id, kind, status, detail, started_at, input_rev, app_version, criteria_fp)"
        " VALUES (?,?,?,?,?,?,?,?,?)",
        (rid, case_id, kind, "running", "", now(), input_rev, app_version, criteria_fp),
    )
    return rid


def finish_run(run_id: str, status: str = "done", detail: str = "") -> None:
    execute("UPDATE runs SET status=?, detail=?, finished_at=? WHERE id=?", (status, detail, now(), run_id))


def get_run(run_id: str) -> dict[str, Any] | None:
    return row("SELECT * FROM runs WHERE id=?", (run_id,))


def save_judgments(case_id: str, run_id: str, judgments: list[dict[str, Any]],
                   overrides: dict[str, dict[str, Any]] | None = None) -> None:
    """The run's rows, with the reviewer overrides carried onto them (item id -> override) in one transaction."""
    t = now()
    ov = overrides or {}
    with connect() as c:
        c.executemany(
            "INSERT INTO judgments(case_id, run_id, item_id, payload_json, override_json, created_at)"
            " VALUES (?,?,?,?,?,?)",
            [(case_id, run_id, j["item_id"], json.dumps(j, ensure_ascii=False),
              json.dumps(ov[j["item_id"]], ensure_ascii=False) if ov.get(j["item_id"]) else None, t)
             for j in judgments],
        )


def _judgment(j: dict[str, Any]) -> dict[str, Any]:
    payload = json.loads(j["payload_json"])
    payload.setdefault("pending", False)  # rows written before background judging existed
    payload["id"] = j["id"]
    payload["run_id"] = j["run_id"]
    payload["override"] = json.loads(j["override_json"]) if j["override_json"] else None
    return payload


def latest_run_id(case_id: str) -> str | None:
    """The judgment run whose rows the screen shows (the newest saved run of the case)."""
    r = row("SELECT run_id FROM judgments WHERE case_id=? ORDER BY id DESC LIMIT 1", (case_id,))
    return r["run_id"] if r else None


def latest_judgments(case_id: str) -> list[dict[str, Any]]:
    """The rows of the case's latest run, read as one snapshot (no other writer in between)."""
    with _lock:
        run_id = latest_run_id(case_id)
        if not run_id:
            return []
        return [_judgment(j) for j in rows("SELECT * FROM judgments WHERE case_id=? AND run_id=? ORDER BY id",
                                           (case_id, run_id))]


def get_judgment(judgment_id: int) -> dict[str, Any] | None:
    r = row("SELECT * FROM judgments WHERE id=?", (judgment_id,))
    return _judgment(r) if r else None


def settle_judgment(judgment_id: int, payload: dict[str, Any], override: dict[str, Any] | None,
                    audit_record: dict[str, Any] | None = None) -> None:
    """Background judging: write a decided payload and the row's override (None clears it), plus an optional
    audit record {action, case_id, target, actor, detail}, in one transaction. A crash in between cannot leave
    a decided row with an override that should have been dropped."""
    with connect() as c:
        c.execute("UPDATE judgments SET payload_json=?, override_json=? WHERE id=?",
                  (json.dumps(payload, ensure_ascii=False),
                   json.dumps(override, ensure_ascii=False) if override else None, judgment_id))
        if audit_record:
            a = audit_record
            c.execute(_AUDIT_SQL, _audit_values(a["action"], a.get("case_id"), a.get("target", ""),
                                                a.get("actor", "system"), a.get("detail") or {}))


def set_judgment_override(judgment_id: int, override: dict[str, Any] | None) -> None:
    execute(
        "UPDATE judgments SET override_json=? WHERE id=?",
        (json.dumps(override, ensure_ascii=False) if override else None, judgment_id),
    )


# ---- audit -------------------------------------------------------------------

_AUDIT_SQL = "INSERT INTO audit(ts, actor, action, case_id, target, detail_json) VALUES (?,?,?,?,?,?)"


def _audit_values(action: str, case_id: str | None, target: str, actor: str, detail: dict[str, Any]) -> tuple:
    """The row of a new audit record; its detail passes the allowlist of its action (sanitise_audit) first."""
    return (now(), actor, action, case_id, target, json.dumps(sanitise_audit(action, detail), ensure_ascii=False))


def audit(action: str, case_id: str | None = None, target: str = "", actor: str = "reviewer", **detail: Any) -> None:
    execute(_AUDIT_SQL, _audit_values(action, case_id, target, actor, detail))


def list_audit(case_id: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
    """The newest audit records as the allowlist permits them (`_audit_detail`, also for a record the start-up
    scrub has not reached): every row is shown, a record whose detail cannot be read, is too large or too deep as a
    coded marker; a damaged audit table gives an empty list (its error type logged), never an error on the screen."""
    try:
        if case_id:
            out = rows("SELECT * FROM audit WHERE case_id=? ORDER BY id DESC LIMIT ?", (case_id, limit))
        else:
            out = rows("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (limit,))
    except sqlite3.DatabaseError as e:
        _log.warning("audit records could not be read (%s)", type(e).__name__)
        return []
    for a in out:
        a["detail"] = _audit_detail(str(a.get("action") or ""), a.pop("detail_json", None))
    return out


# ---- removing a case ---------------------------------------------------------------------------------------------

def delete_case(case_id: str) -> bool:
    """Remove a case from the list: its rows in every table that is keyed by the case or by one of its documents,
    in one transaction. The audit log keeps its lines (ids only) and gets one more («case.deleted»). Files are
    the caller's business (pipeline.delete_case). False when there is no such case."""
    with connect() as c:
        if c.execute("SELECT 1 FROM cases WHERE id=?", (case_id,)).fetchone() is None:
            return False
        doc_ids = [r["id"] for r in c.execute("SELECT id FROM documents WHERE case_id=?", (case_id,)).fetchall()]
        tables = [r["name"] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
        keyed: dict[str, set[str]] = {}
        for t in tables:
            if t in ("cases", "audit", "documents") or t.startswith("sqlite_"):
                continue
            keyed[t] = {r["name"] for r in c.execute(f'PRAGMA table_info("{t}")').fetchall()}
        # rows that point at a document first, then rows of the case, the documents, the case itself
        for t, cols in keyed.items():
            if "doc_id" in cols and "case_id" not in cols and doc_ids:
                c.executemany(f'DELETE FROM "{t}" WHERE doc_id=?', [(d,) for d in doc_ids])
        for t, cols in keyed.items():
            if "case_id" in cols:
                c.execute(f'DELETE FROM "{t}" WHERE case_id=?', (case_id,))
        c.execute("DELETE FROM documents WHERE case_id=?", (case_id,))
        c.execute("DELETE FROM cases WHERE id=?", (case_id,))
    audit("case.deleted", case_id, case_id, documents=len(doc_ids))
    return True
