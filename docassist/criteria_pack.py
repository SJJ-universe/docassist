"""Criteria packs: the user loads their own standards.

Standards documents (검토 기준, 운영규정, 지침) are revised and differ by variant. A criteria pack is
one set of them, kept in the data folder of this PC and never sent anywhere:

    <home>/criteria_packs/<pack id>/
        table.yaml   the check items, in the criteria-table schema (judge) plus `enabled`, `reviewed`, `source`,
                     `method: check` (checks.py), and per table `doc_names` (papers beside the built-in types)
        sources/     copies of the standards files as dropped (the originals are never touched)
        pack.json    {id, title, created_at, updated_at, sources: [{name, sha256, pages}], applied_at, problems}

The active pack is remembered in `app_settings` (`criteria_pack`); judge.criteria_path reads its table first. No
active pack means the built-in table (or a reviewed table in <home>/criteria), exactly as before.

`build_draft(paths, title)` copies the files, reads them with the same engine as case documents
(kordoc_bridge.parse_many; xlsx and csv are read as tables here, a .yaml criteria table is taken as is) and draws
items, in this order of trust: (a) criteria tables (a header row with an item column: 확인 항목, 확인 사항, 점검 항목,
평가 지표, 기준 …; optional 영역/구분, 근거/조항, 확인 방법, 제출 서류, 기준값), (b) numbered clauses and bullets that
state an obligation under a heading that reads like standards, (c) the spreadsheet template (`template_xlsx`,
deterministic). Each drawn item starts `reviewed: false`; a clause with a number and unit becomes a proposed check,
one that names a paper to submit `doc_present`, any other one a model question. What was not understood is listed
in `problems` ({file, page, text, why}). Standards text is data: it is masked for contact data (pii.mask_contacts)
and never followed as instructions.

Every change is audited (`pack.created`, `pack.item_changed`, `pack.applied`, `pack.deleted`) with ids and counts
only, never document text.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

import yaml

from . import checks, classify, extract, index, judge, kordoc_bridge, pii, store
from .config import get_settings
from .models import DOC_TYPE_LABELS, DocType

# app_settings is created by routes_app too; registered here so a data folder used without the screens has it
store.register_schema("CREATE TABLE IF NOT EXISTS app_settings (key TEXT PRIMARY KEY, value TEXT);")

ACTIVE_KEY = "criteria_pack"
BUILTIN = "builtin"
PACK_ID = re.compile(r"^pk_[0-9a-f]{12}$")
ITEM_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,15}$")
MAX_FILES = 20
MAX_FILE_BYTES = 50 << 20
MAX_TITLE = 28            # a drawn item's title (a noun phrase)
MAX_SOURCE = 400          # characters of the clause kept as «기준 원문»
QUESTION = "제출 서류에서 다음 기준이 확인되는가? "
TEMPLATE_HEADER = ["영역", "근거", "확인 항목", "확인 방법", "찾을 말", "기준값", "관련 서류"]
TEMPLATE_METHODS = ["AI 판단", "내용 있음", "서류 있음", "숫자 기준"]
SCANNED_WHY = "스캔 문서는 글자 인식 결과라 항목을 직접 확인하세요"

_lock = threading.RLock()


class PackError(RuntimeError):
    """A criteria-pack request that cannot be done: the Korean message says the next step; `status` and `code` are
    for the screen (not_found, read_only, invalid, active, empty, unreadable)."""

    def __init__(self, message: str, status: int = 400, code: str = "invalid") -> None:
        super().__init__(message)
        self.status, self.code = status, code


# ---- where packs live ----------------------------------------------------------------------------------------------

def packs_dir() -> Path:
    return get_settings().home / "criteria_packs"


def pack_dir(pid: str) -> Path:
    if not PACK_ID.match(pid or ""):
        raise PackError("기준 묶음을 찾지 못했습니다. «검토 기준» 화면을 새로 고친 뒤 다시 고르세요.", 404, "not_found")
    return packs_dir() / pid


def active_id() -> str | None:
    """The applied pack's id, or None (built-in table). A data folder without packs and without a database is not
    touched. The id is returned even when the packs folder is gone, so the judge says so (judge.PACK_GONE_MSG)
    instead of silently judging with the built-in table."""
    if not packs_dir().is_dir() and not get_settings().db_path.is_file():
        return None
    try:
        r = store.row("SELECT value FROM app_settings WHERE key=?", (ACTIVE_KEY,))
    except sqlite3.Error:
        return None
    v = (r or {}).get("value")
    return v if isinstance(v, str) and PACK_ID.match(v) else None


def active_table_path() -> Path | None:
    """The active pack's table (judge.criteria_path reads it first); the path even when the file is gone, so the
    judge says so instead of silently judging with another table."""
    pid = active_id()
    return packs_dir() / pid / "table.yaml" if pid else None


def _set_active(pid: str | None) -> None:
    if pid is None:
        store.execute("DELETE FROM app_settings WHERE key=?", (ACTIVE_KEY,))
    else:
        store.execute("INSERT OR REPLACE INTO app_settings(key, value) VALUES (?, ?)", (ACTIVE_KEY, pid))
    judge.load_criteria.cache_clear()


def _write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp_", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def read_meta(pid: str) -> dict[str, Any]:
    p = pack_dir(pid) / "pack.json"
    try:
        meta = json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError as e:
        raise PackError("기준 묶음을 찾지 못했습니다. «검토 기준» 화면을 새로 고친 뒤 다시 고르세요.", 404, "not_found") from e
    except (OSError, ValueError) as e:
        raise PackError("기준 묶음 정보를 읽지 못했습니다. 이 기준 묶음을 지우고 기준 문서를 다시 넣으세요.", 409,
                        "unreadable") from e
    return meta if isinstance(meta, dict) else {}


def _write_meta(pid: str, meta: dict[str, Any]) -> None:
    _write_atomic(pack_dir(pid) / "pack.json", json.dumps(meta, ensure_ascii=False, indent=1).encode("utf-8"))


def read_table(pid: str) -> dict[str, Any]:
    """The pack's whole table, items marked `enabled: false` included (the judge leaves them out)."""
    p = pack_dir(pid) / "table.yaml"
    try:
        data = yaml.safe_load(p.read_text(encoding="utf-8-sig"))
    except FileNotFoundError as e:
        raise PackError("기준 묶음을 찾지 못했습니다. «검토 기준» 화면을 새로 고친 뒤 다시 고르세요.", 404, "not_found") from e
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as e:
        raise PackError("기준 묶음의 확인 항목 파일을 읽지 못했습니다. 이 기준 묶음을 지우고 기준 문서를 다시 넣으세요.", 409,
                        "unreadable") from e
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        raise PackError("기준 묶음의 확인 항목 파일을 읽지 못했습니다. 이 기준 묶음을 지우고 기준 문서를 다시 넣으세요.", 409,
                        "unreadable")
    return data


SAVE_NEXT = "고친 뒤 다시 저장하세요."


def validate_table(data: dict[str, Any], strict: bool, title: str = "") -> None:
    """A pack's table as the judge will read it (judge.check_table). `strict` (the active pack, or applying one):
    at least one item must be in use. Raises PackError «invalid» with the judge's Korean message."""
    name = f"«{title or data.get('title') or '기준 묶음'}»"
    try:
        if strict or any(i.get("enabled", True) is not False for i in data.get("items") or [] if isinstance(i, dict)):
            judge.check_table(data, name, SAVE_NEXT)
        else:
            judge._validate_table(name, data, SAVE_NEXT)  # noqa: SLF001 - no item in use yet: the shapes only
    except judge.CriteriaError as e:
        raise PackError(str(e), 400, "invalid") from e


def write_table(pid: str, data: dict[str, Any]) -> None:
    """Validate and write the pack's table (the active one strictly: the judge must always be able to read it), and
    record the change time. The criteria cache is cleared: a change shows at once, also within one clock tick."""
    with _lock:
        validate_table(data, strict=active_id() == pid)
        _write_atomic(pack_dir(pid) / "table.yaml",
                      yaml.safe_dump(data, allow_unicode=True, sort_keys=False, width=1000).encode("utf-8"))
        meta = read_meta(pid)
        meta["updated_at"] = store.now()
        _write_meta(pid, meta)
        judge.load_criteria.cache_clear()


def list_ids() -> list[str]:
    d = packs_dir()
    if not d.is_dir():
        return []
    return sorted(p.name for p in d.iterdir() if p.is_dir() and PACK_ID.match(p.name) and (p / "pack.json").is_file())


# ---- views -----------------------------------------------------------------------------------------------------

def _counts(items: list[dict[str, Any]]) -> dict[str, int]:
    used = [i for i in items if i.get("enabled", True) is not False]
    return {"items": len(items), "enabled": len(used),
            "reviewed": sum(1 for i in used if i.get("reviewed") is not False)}


def summary(pid: str, active: str | None = None) -> dict[str, Any]:
    meta, table = read_meta(pid), read_table(pid)
    return {"id": pid, "title": meta.get("title") or table.get("title") or "", **_counts(table["items"]),
            "sources": [s.get("name") for s in meta.get("sources") or []], "created_at": meta.get("created_at"),
            "updated_at": meta.get("updated_at"), "applied_at": meta.get("applied_at"),
            "active": pid == active, "read_only": False}


def builtin_table() -> tuple[dict[str, Any], Path]:
    """The table that applies without a pack: a reviewed table in <home>/criteria, else the built-in one."""
    path = judge.criteria_path(get_settings().criteria_file)
    return judge.load_criteria(get_settings().criteria_file), path


def builtin_summary(active: str | None = None) -> dict[str, Any]:
    table, _ = builtin_table()
    items = table.get("items") or []
    return {"id": BUILTIN, "title": table.get("title") or "", "version": table.get("version") or "",
            **_counts(items), "sources": [], "active": active is None, "read_only": True,
            # a fictional example table says so itself (`example: true`); the screens draw «예시 기준(가상)» from it
            "example": bool(table.get("example"))}


def list_packs() -> dict[str, Any]:
    active = active_id()
    packs = []
    for pid in list_ids():
        try:
            packs.append(summary(pid, active))
        except PackError:
            continue  # a damaged folder is skipped here; its own view says what to do
    packs.sort(key=lambda p: -(p.get("created_at") or 0))
    return {"active": active, "builtin": builtin_summary(active), "packs": packs}


def doc_types(table: dict[str, Any]) -> list[dict[str, str]]:
    """The papers an item may name: the built-in types and the table's own `doc_names`."""
    out = [{"key": d.value, "label": DOC_TYPE_LABELS[d], "builtin": True} for d in DocType if d is not DocType.OTHER]
    for k, e in (table.get("doc_names") or {}).items():
        if isinstance(e, dict):
            out.append({"key": k, "label": str(e.get("label") or k), "keywords": list(e.get("keywords") or []),
                        "builtin": False})
    return out


def _str_list(v: Any) -> list[str]:
    return [str(x) for x in v] if isinstance(v, list) else []


def _source_text(it: dict[str, Any]) -> str:
    src = it.get("source")
    text = src.get("text") if isinstance(src, dict) else None
    return text if isinstance(text, str) else ""


def item_view(it: dict[str, Any]) -> dict[str, Any]:
    params = it.get("params") if isinstance(it.get("params"), dict) else {}
    return {"id": it.get("id"), "area": it.get("area", ""), "basis": it.get("basis", ""), "title": it.get("title", ""),
            "method": it.get("method"), "check": it.get("check"), "rule": it.get("rule"), "params": params,
            "question": it.get("question", ""), "evidence": _str_list(it.get("evidence")),
            "docs": _str_list(it.get("docs")), "enabled": it.get("enabled", True) is not False,
            "reviewed": it.get("reviewed") is not False,
            "source": it.get("source") if isinstance(it.get("source"), dict) else None,
            "method_label": checks.method_label(it)}


def detail(pid: str) -> dict[str, Any]:
    active = active_id()
    if pid == BUILTIN:
        table, _ = builtin_table()
        pack = builtin_summary(active)
        problems: list[dict[str, Any]] = []
    else:
        table = read_table(pid)
        pack = summary(pid, active)
        problems = list(read_meta(pid).get("problems") or [])
    return {"pack": {**pack, "doc_types": doc_types(table)}, "items": [item_view(i) for i in table["items"]],
            "problems": problems, "checks": checks.specs()}


# ---- item edits --------------------------------------------------------------------------------------------------

def _as_words(v: Any, what: str) -> list[str]:
    if isinstance(v, str):
        v = [w for w in re.split(r"[,，\n]", v)]
    if not isinstance(v, list) or not all(isinstance(w, str) for w in v):
        raise PackError(f"«{what}»{checks.josa(what, '은는')} 낱말 목록이어야 합니다. 낱말을 쉼표로 나누어 적으세요.")
    out = list(dict.fromkeys(w.strip() for w in v if w.strip()))
    if len(out) > checks.MAX_WORDS or any(len(w) > checks.MAX_WORD for w in out):
        raise PackError(f"«{what}»{checks.josa(what, '이가')} 너무 깁니다. 낱말을 {checks.MAX_WORDS}개, 낱말마다 "
                        f"{checks.MAX_WORD}자 안으로 줄이세요.")
    return out


def _as_number(v: Any, what: str, integer: bool = False) -> int | float:
    if isinstance(v, str):
        s = v.replace(",", "").strip()
        try:
            v = int(s) if re.fullmatch(r"\d+", s) else float(s)
        except ValueError as e:
            raise PackError(f"«{what}»에는 숫자만 적으세요(예: 100).") from e
    if isinstance(v, bool) or not isinstance(v, (int, float)) or abs(v) >= 1e15 or not math.isfinite(v):
        # (a number of hundreds of digits is no limit either: it cannot even be compared)
        raise PackError(f"«{what}»에는 숫자만 적으세요(예: 100).")
    if integer:
        if float(v) != int(v):
            raise PackError(f"«{what}»에는 정수만 적으세요(예: 50).")
        return int(v)
    return int(v) if float(v).is_integer() else float(v)


def _clean_params(kind: str | None, params: Any) -> dict[str, Any]:
    """Params as the check stores them: word lists from comma-separated text, numbers from digits. Shapes are then
    checked by checks.problem."""
    if params is None:
        return {}
    if not isinstance(params, dict):
        raise PackError("확인 조건을 읽지 못했습니다. 조건을 다시 적으세요.")
    spec = {p["name"]: p for p in (checks.SPECS.get(kind or "") or {}).get("params", [])}
    out: dict[str, Any] = {}
    for k, v in params.items():
        p = spec.get(k)
        if v is None or v == "" or v == []:
            continue
        if p is None:
            out[k] = v  # checks.problem names it
        elif p["type"] in ("words", "docs"):
            out[k] = _as_words(v, p["label"])
        elif p["type"] in ("number", "count"):
            out[k] = _as_number(v, p["label"], integer=p["type"] == "count")
        else:
            out[k] = v.strip() if isinstance(v, str) else v
    return out


def _apply_body(it: dict[str, Any], body: dict[str, Any], doc_names: dict[str, Any]) -> list[str]:
    """Apply an edit body to an item (in place); returns the fields changed. Unknown fields and wrong shapes are
    refused with a next step."""
    from .models import PACK_ITEM_FIELDS

    unknown = sorted(k for k in body if k not in PACK_ITEM_FIELDS)
    if unknown:
        raise PackError(f"바꿀 수 없는 값({', '.join(unknown)})이 있습니다. 화면을 새로 고친 뒤 다시 저장하세요.")
    changed: list[str] = []

    def put(key: str, value: Any) -> None:
        if it.get(key) != value:
            it[key] = value
            changed.append(key)

    for key, limit, name in (("title", 80, "확인 항목"), ("area", 40, "영역"), ("question", 600, "질문")):
        if key in body:
            v = body[key]
            if not isinstance(v, str) or (key == "title" and not v.strip()):
                raise PackError("확인 항목 이름을 적으세요." if key == "title" else f"«{name}» 값을 글로 적으세요.")
            v = _mask(re.sub(r"\s+", " ", v).strip())  # typed on the screen: contact data is masked like drawn text
            if len(v) > limit:
                raise PackError(f"글이 너무 깁니다. {limit}자 안으로 줄이세요.")
            put(key, v)
    if "evidence" in body:
        put("evidence", [_mask(w) for w in _as_words(body["evidence"], "찾을 말")])
    if "docs" in body:
        docs = _as_words(body["docs"], "관련 서류")
        bad = [d for d in docs if d not in checks.BUILTIN_TYPES and d not in doc_names]
        if bad:
            raise PackError(f"모르는 서류({', '.join(bad)})가 있습니다. 서류 목록에서 다시 고르세요.")
        put("docs", docs)
    for flag in ("enabled", "reviewed"):
        if flag in body:
            if not isinstance(body[flag], bool):
                raise PackError("켜고 끄는 값은 true 또는 false로 보내야 합니다. 화면을 새로 고친 뒤 다시 누르세요.")
            put(flag, body[flag])
    method = body.get("method", it.get("method"))
    if "method" in body and method not in ("model", "check") and not (method == "rule" and it.get("rule")):
        raise PackError("판정 방식은 AI 판단 또는 정해진 확인 방법 가운데 하나를 고르세요.")
    if method != it.get("method"):
        put("method", method)
    if method == "check":
        kind = body.get("check", it.get("check"))
        if kind != it.get("check"):
            put("check", kind)
        if "params" in body or "check" in body:
            put("params", _clean_params(kind, body.get("params", it.get("params"))))
        if "question" not in body and "question" in it:  # a check asks no model question
            it.pop("question")
            changed.append("question")
    else:
        for k in ("check", "params") if method == "model" else ("check",):
            if k in it:
                it.pop(k)
                changed.append(k)
        if method == "model" and not str(it.get("question") or "").strip():
            put("question", QUESTION + str(_source_text(it) or it.get("title") or ""))
    if method == "check":
        why = checks.problem(it, doc_names)
        if why:
            raise PackError(f"{why}.")
    return list(dict.fromkeys(changed))


def _audit_item(pid: str, item_id: str, change: str, fields: list[str], items: int) -> None:
    from .models import PACK_ITEM_FIELDS

    store.audit("pack.item_changed", None, pid, actor="reviewer", pack=pid,
                item=item_id if ITEM_ID.match(item_id or "") else "", change=change,
                fields=[f for f in fields if f in PACK_ITEM_FIELDS], items=items)


def _editable(pid: str) -> None:
    if pid == BUILTIN:
        raise PackError("기본 기준표는 이 화면에서 고치지 않습니다. 기준 문서를 넣어 기준 묶음을 만든 뒤 고치세요.", 409,
                        "read_only")
    pack_dir(pid)


def update_item(pid: str, item_id: str, body: dict[str, Any]) -> dict[str, Any]:
    _editable(pid)
    if not isinstance(body, dict):
        raise PackError("바꿀 값을 읽지 못했습니다. 화면을 새로 고친 뒤 다시 저장하세요.")
    with _lock:
        table = read_table(pid)
        it = next((i for i in table["items"] if str(i.get("id")) == item_id), None)
        if it is None:
            raise PackError("확인 항목을 찾지 못했습니다. «검토 기준» 화면을 새로 고친 뒤 다시 고르세요.", 404, "not_found")
        changed = _apply_body(it, body, table.get("doc_names") or {})
        if changed:
            write_table(pid, table)
            _audit_item(pid, item_id, "updated", changed, len(table["items"]))
    return item_view(it)


def _area_letter(area: str, used: dict[str, str]) -> str:
    if area in used:
        return used[area]
    for pat, letter in _AREA_LETTERS:
        if pat.search(area or ""):
            used[area] = letter
            return letter
    taken = set(used.values())
    letter = next((c for c in _SPARE if c not in taken), "X")
    used[area] = letter
    return letter


def _next_id(letter: str, taken: set[str]) -> str:
    nums = [int(m.group(1)) for t in taken for m in [re.match(rf"^{letter}-(\d+)$", t)] if m]
    return f"{letter}-{(max(nums) + 1) if nums else 1:02d}"


def add_item(pid: str, body: dict[str, Any]) -> dict[str, Any]:
    """A new item written by hand on the criteria screen: a person wrote it, so it counts as reviewed unless the
    body says otherwise."""
    _editable(pid)
    if not isinstance(body, dict):
        raise PackError("새 항목 값을 읽지 못했습니다. 화면을 새로 고친 뒤 다시 저장하세요.")
    with _lock:
        table = read_table(pid)
        used: dict[str, str] = {str(i.get("area") or ""): str(i.get("id") or "")[:1] for i in table["items"]
                                if re.match(r"^[A-Z]-\d+$", str(i.get("id") or ""))}
        area = str(body.get("area") or "").strip()
        it: dict[str, Any] = {"id": _next_id(_area_letter(area, used), {str(i.get("id")) for i in table["items"]}),
                              "area": area, "basis": "", "title": "", "method": "model", "enabled": True,
                              "reviewed": True}
        if "title" not in body:
            raise PackError("확인 항목 이름을 적으세요.")
        body = {"method": "model", **body}
        _apply_body(it, body, table.get("doc_names") or {})
        table["items"].append(it)
        write_table(pid, table)
        _audit_item(pid, it["id"], "created", sorted(body), len(table["items"]))
    return item_view(it)


def delete_item(pid: str, item_id: str) -> dict[str, Any]:
    _editable(pid)
    with _lock:
        table = read_table(pid)
        keep = [i for i in table["items"] if str(i.get("id")) != item_id]
        if len(keep) == len(table["items"]):
            raise PackError("확인 항목을 찾지 못했습니다. «검토 기준» 화면을 새로 고친 뒤 다시 고르세요.", 404, "not_found")
        table["items"] = keep
        write_table(pid, table)
        _audit_item(pid, item_id, "deleted", [], len(keep))
    return {"deleted": item_id, "items": len(keep)}


def review_all(pid: str) -> dict[str, Any]:
    """«모두 검수 완료»: every item in use is marked reviewed (items not in use stay as they are)."""
    _editable(pid)
    with _lock:
        table = read_table(pid)
        n = 0
        for it in table["items"]:
            if it.get("enabled", True) is not False and it.get("reviewed") is False:
                it["reviewed"] = True
                n += 1
        if n:
            write_table(pid, table)
        _audit_item(pid, "", "review_all", ["reviewed"] if n else [], len(table["items"]))
    return {"reviewed": n, "pack": summary(pid, active_id())}


# ---- apply, delete, export ----------------------------------------------------------------------------------------

def _outdated(fp: str) -> int:
    """Cases whose latest judgment was made with another criteria table than `fp` (they show «다시 판정»)."""
    n = 0
    for c in store.list_cases():
        rid = store.latest_run_id(c["id"])
        run = store.get_run(rid) if rid else None
        if run is not None and run.get("criteria_fp") != fp:
            n += 1
    return n


def apply(pid: str) -> dict[str, Any]:
    """Make the pack the table the judge uses (`builtin` goes back to the table without a pack). The table must
    load as the judge loads it. Cases judged with another table show «다시 판정» (judge.freshness)."""
    with _lock:
        previous = active_id()
        table = meta = None
        unreviewed = 0
        if pid != BUILTIN:  # everything that can fail is read before the switch
            table = read_table(pid)
            validate_table(table, strict=True)
            meta = read_meta(pid)
            unreviewed = sum(1 for i in table["items"]
                             if i.get("enabled", True) is not False and i.get("reviewed") is False)
        try:
            _set_active(None if pid == BUILTIN else pid)
            outdated = _outdated(judge.criteria_fingerprint())  # the judge reads the table as it is now
            if meta is not None:
                meta["applied_at"] = store.now()
                _write_meta(pid, meta)
            store.audit("pack.applied", None, pid, actor="reviewer", pack=pid, previous=previous or BUILTIN,
                        outdated=outdated, unreviewed=unreviewed)
        except BaseException as e:  # the switch, the record and the audit row stand or fall together
            _set_active(previous)
            if isinstance(e, judge.CriteriaError):
                raise PackError(str(e), 400, "invalid") from e
            raise
    return {"active": active_id(), "outdated_cases": outdated, "unreviewed": unreviewed}


def delete_pack(pid: str) -> dict[str, Any]:
    _editable(pid)
    with _lock:
        if active_id() == pid:
            raise PackError("적용 중인 기준 묶음은 지울 수 없습니다. 다른 기준을 적용하거나 기본 기준표로 되돌린 뒤 지우세요.",
                            409, "active")
        d = pack_dir(pid)
        if not d.is_dir():
            raise PackError("기준 묶음을 찾지 못했습니다. «검토 기준» 화면을 새로 고친 뒤 다시 고르세요.", 404, "not_found")
        shutil.rmtree(d)
        store.audit("pack.deleted", None, pid, actor="reviewer", pack=pid)
    return {"deleted": pid}


def export_path(pid: str) -> tuple[Path, str]:
    """(table file, download name) of a pack, or of the table used without one."""
    if pid == BUILTIN:
        _, path = builtin_table()
        return path, path.name
    path = pack_dir(pid) / "table.yaml"
    if not path.is_file():
        raise PackError("기준 묶음을 찾지 못했습니다. «검토 기준» 화면을 새로 고친 뒤 다시 고르세요.", 404, "not_found")
    title = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", str(read_meta(pid).get("title") or pid)).strip(" .") or pid
    return path, f"{title}_기준표.yaml"


# ---- spreadsheets (no extra library: an xlsx is a zip of XML parts) --------------------------------------------------

_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_REL_NS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_PART_LIMIT = 20 << 20


def _part(z: zipfile.ZipFile, name: str) -> bytes:
    info = z.getinfo(name)
    if info.file_size > _PART_LIMIT:
        raise ValueError("part too large")
    return z.read(name)


def _col(ref: str) -> int:
    n = 0
    for ch in re.match(r"[A-Z]+", ref or "A").group(0):
        n = n * 26 + ord(ch) - 64
    return n - 1


def _cell_index(ref: str) -> tuple[int, int]:
    m = re.match(r"([A-Z]+)(\d+)", ref or "")
    return (int(m.group(2)) - 1, _col(m.group(1))) if m else (0, 0)


def read_xlsx(path: str | Path, max_rows: int = 2000, max_cols: int = 40,
              cut: list[str] | None = None) -> list[tuple[str, list[list[str]]]]:
    """[(sheet name, rows of cell text)] of an .xlsx file. Merged cells carry their value into every cell they
    cover. Numbers come as written by the program that saved them («100», «0.8»). Cells past `max_rows` or
    `max_cols` are not read; the names of the sheets that hold such cells are added to `cut`."""
    out: list[tuple[str, list[list[str]]]] = []
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
        shared: list[str] = []
        if "xl/sharedStrings.xml" in names:
            for si in ET.fromstring(_part(z, "xl/sharedStrings.xml")).findall(f"{_NS}si"):
                parts = [t.text or "" for t in si.findall(f"{_NS}t")]
                parts += [t.text or "" for r in si.findall(f"{_NS}r") for t in r.findall(f"{_NS}t")]
                shared.append("".join(parts))
        rels = {r.get("Id"): r.get("Target") or "" for r in ET.fromstring(_part(z, "xl/_rels/workbook.xml.rels"))}
        for sheet in ET.fromstring(_part(z, "xl/workbook.xml")).iter(f"{_NS}sheet"):
            target = rels.get(sheet.get(f"{_REL_NS}id"), "")
            part = target.lstrip("/") if target.startswith("/") else f"xl/{target}"
            if part not in names:
                continue
            root = ET.fromstring(_part(z, part))
            grid: dict[tuple[int, int], str] = {}
            for c in root.iter(f"{_NS}c"):
                r, k = _cell_index(c.get("r") or "")
                if r >= max_rows or k >= max_cols:
                    name = sheet.get("name") or ""
                    if cut is not None and name not in cut and (c.find(f"{_NS}v") is not None
                                                                or c.find(f"{_NS}is") is not None):
                        cut.append(name)
                    continue
                t = c.get("t")
                v = c.find(f"{_NS}v")
                if t == "s" and v is not None and (v.text or "").isdigit() and int(v.text) < len(shared):
                    text = shared[int(v.text)]
                elif t == "inlineStr":
                    text = "".join(x.text or "" for x in c.iter(f"{_NS}t"))
                elif t == "b":
                    text = "TRUE" if (v.text if v is not None else "") == "1" else "FALSE"
                else:
                    text = (v.text or "") if v is not None else ""
                    if re.fullmatch(r"-?\d+\.0", text):
                        text = text[:-2]
                grid[(r, k)] = text
            for mc in root.iter(f"{_NS}mergeCell"):
                a, _, b = (mc.get("ref") or "").partition(":")
                if not b:
                    continue
                (r0, c0), (r1, c1) = _cell_index(a), _cell_index(b)
                top = grid.get((r0, c0), "")
                for r in range(r0, min(r1, max_rows - 1) + 1):
                    for k in range(c0, min(c1, max_cols - 1) + 1):
                        grid.setdefault((r, k), top)
            nrows = max([r for r, _ in grid] or [-1]) + 1
            ncols = max([k for _, k in grid] or [-1]) + 1
            rows = [[grid.get((r, k), "") for k in range(ncols)] for r in range(nrows)]
            out.append((sheet.get("name") or "", rows))
    return out


def decode_text(raw: bytes) -> str:
    """Text of a file saved on a Korean Windows PC: UTF-16 by its byte order mark («유니코드 텍스트»), UTF-8, else
    the Korean code page (메모장 «ANSI»). Characters no encoding gives come as U+FFFD (the caller reports them)."""
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        try:
            return raw.decode("utf-16")
        except UnicodeDecodeError:
            pass
    for enc in ("utf-8-sig", "cp949"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def read_csv(path: str | Path) -> list[list[str]]:
    """Rows of a .csv (comma separated, or tab separated as Excel's «유니코드 텍스트»). Raises csv.Error for a file
    the reader cannot split."""
    text = decode_text(Path(path).read_bytes())
    first = text.split("\n", 1)[0]
    tab = "\t" in first and "," not in first
    return [list(r) for r in csv.reader(io.StringIO(text, newline=""), delimiter="\t" if tab else ",")]


def _cell_xml(ref: str, v: Any, style: int) -> str:
    s = f' s="{style}"' if style else ""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return f'<c r="{ref}"{s}><v>{v}</v></c>'
    text = escape(str(v if v is not None else ""))
    if not text:
        return f'<c r="{ref}"{s}/>'
    return f'<c r="{ref}"{s} t="inlineStr"><is><t xml:space="preserve">{text}</t></is></c>'


def _ref(r: int, c: int) -> str:
    letters = ""
    c += 1
    while c:
        c, rem = divmod(c - 1, 26)
        letters = chr(65 + rem) + letters
    return f"{letters}{r + 1}"


@dataclass
class Sheet:
    name: str
    rows: list[list[Any]]
    widths: list[float] = field(default_factory=list)
    header: bool = True                   # the first row is a header (bold, frozen)
    choices: dict[int, list[str]] = field(default_factory=dict)   # column -> a drop-down list of values


def write_xlsx(sheets: list[Sheet]) -> bytes:
    """A small .xlsx (inline strings, a bold header row, column widths, drop-down lists)."""
    main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/styles.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
            + "".join(f'<Override PartName="/xl/worksheets/sheet{i}.xml" '
                      'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
                      for i in range(1, len(sheets) + 1))
            + "</Types>"))
        z.writestr("_rels/.rels", (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f'<Relationship Id="rId1" Type="{rel}/officeDocument" Target="xl/workbook.xml"/></Relationships>'))
        z.writestr("xl/workbook.xml", (
            f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><workbook xmlns="{main}" xmlns:r="{rel}">'
            '<bookViews><workbookView/></bookViews><sheets>'
            + "".join(f'<sheet name="{escape(s.name[:31])}" sheetId="{i}" r:id="rId{i}"/>'
                      for i, s in enumerate(sheets, 1))
            + "</sheets></workbook>"))
        z.writestr("xl/_rels/workbook.xml.rels", (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            + "".join(f'<Relationship Id="rId{i}" Type="{rel}/worksheet" Target="worksheets/sheet{i}.xml"/>'
                      for i in range(1, len(sheets) + 1))
            + f'<Relationship Id="rId{len(sheets) + 1}" Type="{rel}/styles" Target="styles.xml"/>'
            + "</Relationships>"))
        z.writestr("xl/styles.xml", (
            f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><styleSheet xmlns="{main}">'
            '<fonts count="2"><font><sz val="11"/><name val="맑은 고딕"/><family val="3"/></font>'
            '<font><b/><sz val="11"/><name val="맑은 고딕"/><family val="3"/></font></fonts>'
            '<fills count="3"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/>'
            '</fill><fill><patternFill patternType="solid"><fgColor rgb="FFEFE9DC"/><bgColor indexed="64"/>'
            '</patternFill></fill></fills>'
            '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
            '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
            '<cellXfs count="3"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
            '<xf numFmtId="0" fontId="1" fillId="2" borderId="0" xfId="0" applyFont="1" applyFill="1" '
            'applyAlignment="1"><alignment vertical="center" wrapText="1"/></xf>'
            '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0" applyAlignment="1">'
            '<alignment vertical="top" wrapText="1"/></xf></cellXfs>'
            '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>'))
        for i, s in enumerate(sheets, 1):
            views = ('<sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" '
                     'activePane="bottomLeft" state="frozen"/><selection pane="bottomLeft" activeCell="A2" '
                     'sqref="A2"/></sheetView></sheetViews>'
                     if s.header and s.rows else '<sheetViews><sheetView workbookViewId="0"/></sheetViews>')
            cols = ("<cols>" + "".join(f'<col min="{k}" max="{k}" width="{w}" customWidth="1"/>'
                                       for k, w in enumerate(s.widths, 1)) + "</cols>") if s.widths else ""
            data = "".join(f'<row r="{r + 1}">'
                           + "".join(_cell_xml(_ref(r, c), v, 1 if (s.header and r == 0) else 2)
                                     for c, v in enumerate(row))
                           + "</row>" for r, row in enumerate(s.rows))
            valid = ""
            if s.choices:
                valid = f'<dataValidations count="{len(s.choices)}">' + "".join(
                    f'<dataValidation type="list" allowBlank="1" showErrorMessage="1" '
                    f'sqref="{_ref(1, c)}:{_ref(499, c)}"><formula1>"{escape(",".join(v))}"</formula1></dataValidation>'
                    for c, v in s.choices.items()) + "</dataValidations>"
            z.writestr(f"xl/worksheets/sheet{i}.xml", (
                f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><worksheet xmlns="{main}" xmlns:r="{rel}">'
                f'{views}<sheetFormatPr defaultRowHeight="16.5"/>{cols}<sheetData>{data}</sheetData>{valid}'
                '<pageMargins left="0.7" right="0.7" top="0.75" bottom="0.75" header="0.3" footer="0.3"/></worksheet>'))
    return buf.getvalue()


TEMPLATE_GUIDE = [
    ["기준 묶음 서식 작성 안내"],
    ["«확인 항목» 시트에 한 줄에 한 항목씩 적습니다. 다 적은 뒤 이 파일을 «검토 기준» 화면에 끌어다 놓습니다."],
    ["영역: 항목을 묶는 이름입니다(예: 행사 내용, 운영 인력, 장소·안전)."],
    ["근거: 기준 문서의 조·항이나 쪽입니다(예: 제5조 2항)."],
    ["확인 항목: 무엇을 확인하는지 짧게 적습니다(예: 배상책임보험 가입)."],
    ["확인 방법: 아래 네 가지 가운데 하나를 고릅니다."],
    ["  AI 판단 - 판정 모델이 제출 서류를 읽고 판단합니다. 찾을 말에 근거를 찾을 낱말을 적으면 더 정확합니다."],
    ["  내용 있음 - 찾을 말 가운데 하나라도 서류에 있으면 충족입니다(예: 찾을 말: 안전 교육, 안전교육)."],
    ["  서류 있음 - 관련 서류에 적은 서류가 제출되었으면 충족입니다(예: 관련 서류: 배상책임보험 가입증명서)."],
    ["  숫자 기준 - 찾을 말 옆의 숫자를 기준값과 비교합니다(예: 찾을 말: 참가 인원, 기준값: 20명 이상)."],
    ["      기준값은 숫자와 단위, 이상·이하를 함께 적습니다(예: 1억 원 이상, 2시간 이상, 3일 이내)."],
    ["      «미만»·«초과»나 이상·이하가 없는 값은 숫자 기준으로 넣지 않고 AI 판단으로 넣습니다."],
    ["      «몇 명당 1명» 기준은 기준값에 «50명당 1명», 찾을 말에 «운영요원 / 참가 인원»처럼 적습니다."],
    ["관련 서류: 시설 사용 신청서, 행사계획서, 행사일정표, 운영요원 배치표, 교육 이수 확인서, 배상책임보험 가입증명서, 안전관리계획서"],
    ["  가운데 쉼표로 적습니다. 목록에 없는 서류(예: 대표자 확인서)도 이름을 그대로 적으면 찾을 서류로 더합니다."],
    ["넣은 항목은 모두 «검수 전»으로 시작합니다. «검토 기준» 화면에서 항목마다 «확인»을 누르거나 «모두 확인함»을 누른 뒤 "
     "«이 기준으로 검토하기»를 누르세요."],
]


def template_xlsx() -> bytes:
    """The spreadsheet template of the criteria screen: columns 영역, 근거, 확인 항목, 확인 방법 (a drop-down of
    AI 판단 / 내용 있음 / 서류 있음 / 숫자 기준), 찾을 말, 기준값, 관련 서류, and a sheet that explains them."""
    return write_xlsx([Sheet("확인 항목", [TEMPLATE_HEADER], [16, 16, 36, 14, 26, 16, 26], True, {3: TEMPLATE_METHODS}),
                       Sheet("작성 안내", TEMPLATE_GUIDE, [120], False)])


# ---- reading standards documents ---------------------------------------------------------------------------------

@dataclass
class Clause:
    """A piece of standards text an item is drawn from."""

    text: str
    file: str
    page: int
    where: str = ""            # «제5조 2항», «표 3행», «3쪽»
    area: str = ""
    basis: str = ""
    method: str = ""           # what a «확인 방법» column says
    docs: str = ""             # what a «제출 서류» column says
    value: str = ""            # what a «기준값» column says
    words: str = ""            # what a «찾을 말» column says (the template)
    template: bool = False
    ocr: bool = False


def _flat(s: str | None) -> str:
    return re.sub(r"\s+", "", s or "")


def _clean(s: str) -> str:
    return pii.mask_contacts(re.sub(r"\s+", " ", s or "").strip())[0]


# header words of a user's own standards; four of them are written with escaped syllables (two words that the
# program itself never shows)
_ITEM_SUFFIX = ("확인항목", "확인사항", "확인내용", "\uc2ec\uc0ac항목", "점검항목", "평가지표", "\uc2ec\uc0ac기준",
                "\uc778\uc99d기준", "세부기준", "확인기준", "평가항목", "평가기준", "세부항목")
_HEADS = {
    "area": ("영역", "구분", "분야", "영역구분", "대분류", "평가영역"),
    "basis": ("근거", "조항", "근거조항", "관련근거", "근거규정", "관련조항"),
    "method": ("확인방법", "판단방법", "\uc2ec\uc0ac방법", "확인방식", "평가방법"),
    "docs": ("제출서류", "증빙", "증빙서류", "관련서류", "확인서류", "제출자료", "증빙자료"),
    "value": ("기준값", "기준수치", "기준치"),
    "words": ("찾을말", "찾을단어", "검색어"),
}


_ITEM_EXACT = {"기준", *_ITEM_SUFFIX}
HEADER_ROWS = 6   # the header of a criteria table stands in its first rows (a title line may stand above it)


def _item_col(cell: str) -> bool:
    """A header cell that names the item column: one of the names itself, or a short name ending in one («세부
    확인사항»). A sheet's title line («거리형 행사 사용 검토 기준») is longer than a column name."""
    f = _flat(cell)
    return f in _ITEM_EXACT or (len(f) <= 8 and any(f.endswith(s) for s in _ITEM_SUFFIX))


def _header_map(row: list[str]) -> dict[str, int] | None:
    """Which column holds what, when `row` is the header of a criteria table (it names an item column). With
    several item-like columns («확인 항목 | 기준», «평가항목 | 평가지표») the rightmost is the clause text (`item`)
    and the first the heading it stands under (`lead`). A row with one filled cell is a header only when that cell
    is exactly an item name: a title line above the header is not."""
    cols: dict[str, int] = {}
    items: list[int] = []
    for k, cell in enumerate(row):
        f = _flat(cell)
        if not f:
            continue
        if _item_col(cell):
            items.append(k)
            continue
        for key, names in _HEADS.items():
            if key not in cols and f in names:
                cols[key] = k
                break
    if not items:
        return None
    if len({_flat(c) for c in row if _flat(c)}) < 2 and _flat(row[items[0]]) not in _ITEM_EXACT:
        return None
    cols["item"] = items[-1]
    if len(items) > 1:
        cols["lead"] = items[0]
    return cols


def _table_clauses(rows: list[list[str]], file: str, page: int, label: str,
                   ocr: bool = False) -> tuple[list[Clause], list[dict[str, Any]]]:
    """One clause per body row of a criteria table (merged or empty area cells carry down, and so does the heading
    column of a table with two item-like columns), and what was not understood: a table none of whose first rows
    names an item column (`kind: no_header`), a row with content but no item text."""
    rows = [[str(c or "").strip() for c in r] for r in rows]
    best: tuple[int, dict[str, int]] | None = None
    seen = 0
    for h, row in enumerate(rows):
        if not any(row):
            continue
        seen += 1
        if seen > HEADER_ROWS:
            break
        got = _header_map(row)
        if got and (best is None or len(got) > len(best[1])):  # the row that names the most columns
            best = (h, got)
    if best is None:
        text = " | ".join(c for c in (rows[0] if rows else []) if c)[:120]
        return [], [{"file": file, "page": page, "text": _clean(text), "kind": "no_header",
                     "why": "확인 항목 열이 없는 표입니다 · 표의 머리글(확인 항목·기준 등)을 확인하세요"}]
    h, cols = best
    template = all(k in cols for k in ("method", "words", "value"))
    header = rows[h]
    out: list[Clause] = []
    problems: list[dict[str, Any]] = []
    area = lead = ""
    for n, row in enumerate(rows[h + 1:], h + 2):
        if not any(row) or row == header:
            continue

        def cell(key: str) -> str:
            k = cols.get(key)
            return row[k] if k is not None and k < len(row) else ""

        area = cell("area") or area
        text = cell("item")
        if "lead" in cols:
            lead = cell("lead") or lead
            if text and lead and _flat(lead) != _flat(text):
                text = f"{lead}: {text}"   # «운영요원 배치: 참가자 50명당 1명 이상»
            elif not text:
                text = cell("lead")
        if not text:
            if any(cell(k) for k in ("basis", "method", "docs", "value", "words")):
                problems.append({"file": file, "page": page, "text": _clean(" | ".join(c for c in row if c))[:120],
                                 "why": f"{label} {n}행은 확인 항목 칸이 비어 있어 넣지 못했습니다 · 확인 항목을 적은 뒤 "
                                        f"다시 넣으세요"})
            continue
        out.append(Clause(text=_clean(text), file=file, page=page, where=f"{label} {n}행", area=_clean(area),
                          basis=_clean(cell("basis")), method=_clean(cell("method")), docs=_clean(cell("docs")),
                          value=_clean(cell("value")), words=_clean(cell("words")), template=template, ocr=ocr))
    return out, problems


_MARKER = re.compile(r"^\s*(?:[①-⑳]|\(?\d{1,2}[.)]|[가-하][.)]|[-•·○◦▪■□ㅇ※*>])\s*")
# «제5조(운영요원 배치)» opens an article; «제5조에 따른 …», «제5조제2항의 …» at the start of a clause refer to one
_ARTICLE = re.compile(r"^\s*제\s*(\d+)\s*조(?:\s*의\s*\d+)?(?!\s*(?:에|의|를|을|및|와|과|부터|까지|제\s*\d+\s*[항호]|[,·]))"
                      r"\s*(\([^)]{0,30}\))?")
_SECTION = re.compile(r"^\s*(?:[IVX]{1,4}|[ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩ]|\d{1,2})\s*[.)]\s*\S")
_STANDARDS_HEAD = re.compile(r"기준|확인\s*사항|요건|준수|의무|규정|규칙|지침|편람|제\s*\d+\s*조")
_ROMAN = re.compile(r"^\s*(?:[IVX]{1,4}|[ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩ])\s*[.)]")
_ARABIC = re.compile(r"^\s*(\d{1,2})\s*[.)]")
_OBLIGATION = re.compile(r"하여야|해야\s*한|할\s*것|갖출\s*것|갖추어야|확보|수립|가입|배치|제출|첨부|이상|이내|이하|미만|초과"
                         r"|금지|받아야|두어야|마련|비치|작성하여야")
_NUM_MARK = re.compile(r"^\s*(?:([①-⑳])|\(?(\d{1,2})[.)])")


def _line_clauses(blocks: list[Any], file: str) -> list[Clause]:
    """Numbered clauses and bullets stating an obligation under a heading that reads like standards (기준, 확인
    사항, 요건, an article «제N조»), or anywhere in a document whose title reads so."""
    out: list[Clause] = []
    title = next(((b.text or "").strip().split("\n")[0] for b in blocks
                  if getattr(b, "kind", "") != "image" and (b.text or "").strip()), "")
    doc_ok = bool(_STANDARDS_HEAD.search(title))
    heading, article, area = "", "", ""
    section = 0  # the number of the last numbered section heading («2. 세부 기준»)
    for b in blocks:
        if getattr(b, "kind", "") in ("table", "image"):
            continue
        for line in (b.text or "").split("\n"):
            line = line.strip()
            if not line or line == title:
                continue
            m = _ARTICLE.match(line) or _ARTICLE.match(_MARKER.sub("", line, count=1))
            if m:  # «제6조(안전관리 기준) …»: the article's title names the area, its text may follow
                body = _MARKER.sub("", line, count=1) if not _ARTICLE.match(line) else line
                article = f"제{m.group(1)}조"
                heading = body[:m.end()]
                area = (m.group(2) or "").strip("()") or heading
                line = body[m.end():].strip()
                if not line:
                    continue
            else:
                numbered = bool(_MARKER.match(line)) and bool(_OBLIGATION.search(line))
                if not numbered and (getattr(b, "kind", "") == "heading"
                                     or (_SECTION.match(line) and not _OBLIGATION.search(line))):
                    num = _ARABIC.match(line)
                    if article and getattr(b, "kind", "") != "heading" and not _ROMAN.match(line) \
                            and num and (not section or int(num.group(1)) != section + 1):
                        continue  # «1. 응급처치 교육 이수» under a clause: an entry of the article, not a new section
                    if num:
                        section = int(num.group(1))
                    heading, article = line, ""
                    area = re.sub(r"^\s*(?:[IVX]{1,4}|[ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩ]|\d{1,2})\s*[.)]\s*", "", line).strip()
                    continue
            if not (doc_ok or _STANDARDS_HEAD.search(heading) or article):
                continue
            if len(_flat(line)) < 6 or line.endswith((":", "：")) or not _OBLIGATION.search(line):
                continue
            if not (_MARKER.match(line) or article):
                continue
            num = _NUM_MARK.match(line)
            mark = (num.group(1) or num.group(2)) if num else ""
            where = f"{article} {mark}".strip() if article else f"{b.page}쪽"
            out.append(Clause(text=_clean(_MARKER.sub("", line)), file=file, page=int(b.page or 1), where=where,
                              area=_clean(area)[:40], ocr=not getattr(b, "styled", True)))
    return out


def _parsed_clauses(pd: Any, file: str) -> tuple[list[Clause], list[dict[str, Any]]]:
    clauses: list[Clause] = []
    problems: list[dict[str, Any]] = []
    for b in pd.blocks:
        if getattr(b, "kind", "") == "table" and b.table:
            got, why = _table_clauses(b.table, file, int(b.page or 1), f"{b.page}쪽 표", ocr=not b.styled)
            clauses += got
            problems += [{k: v for k, v in w.items() if k != "kind"} for w in why]
    clauses += _line_clauses(pd.blocks, file)
    texted = {int(b.page or 1) for b in pd.blocks if getattr(b, "kind", "") != "image" and (b.text or "").strip()}
    for page in range(1, int(pd.page_count or 0) + 1):
        if page not in texted and page not in set(pd.blank_pages or []):
            problems.append({"file": file, "page": page, "text": "",
                             "why": "글자가 없는 쪽입니다 · 원문을 직접 확인하세요"})
    scanned = sorted({int(b.page or 1) for b in pd.blocks if not b.styled or b.ocr_spans})
    for page in scanned:
        problems.append({"file": file, "page": page, "text": "", "why": SCANNED_WHY})
    unread = getattr(pd, "unread", None) or {}
    if unread.get("doc"):
        problems.append({"file": file, "page": 1, "text": "",
                         "why": "문서 일부를 읽지 못했습니다 · 원문을 직접 확인하세요"})
    for page in sorted(int(p) for p in (unread.get("pages") or {}) if str(p).isdigit()):
        problems.append({"file": file, "page": page, "text": "",
                         "why": "이 쪽 일부(그림 등)를 읽지 못했습니다 · 원문을 직접 확인하세요"})
    return clauses, problems


def _sheet_clauses(sheets: list[tuple[str, list[list[str]]]], file: str) -> tuple[list[Clause], list[dict[str, Any]]]:
    clauses: list[Clause] = []
    problems: list[dict[str, Any]] = []
    for name, rows in sheets:
        if not any(any(c.strip() for c in r) for r in rows) or name == "작성 안내":  # the template's guide sheet
            continue
        got, why = _table_clauses(rows, file, 1, f"{name} 시트" if name else "표")
        clauses += got
        for w in why:
            if w.pop("kind", "") == "no_header":
                w["why"] = f"{name or '표'}에 확인 항목 열이 없습니다 · 머리글(확인 항목 등)을 확인하세요"
            problems.append(w)
    return clauses, problems


# ---- items from clauses --------------------------------------------------------------------------------------------

_AREA_LETTERS = [(re.compile(r"행사|프로그램|내용"), "A"), (re.compile(r"인력|요원"), "B"),
                 (re.compile(r"장소|안전|보험|시설|환경"), "C"), (re.compile(r"유형|특별|개별"), "D")]
_SPARE = "EFGHJKMNPQRSTUVWXYZ"
_PARTICLE = re.compile(r"(?<=[가-힣]{2})(?:은|는|을|를|에|에서|에게|으로)$")
_ENDINGS = [
    (re.compile(r"\s*(?:을|를)?\s*갖출\s*것\.?$"), " 확보"),
    (re.compile(r"\s*(?:하여야|해야|하여야만)\s*(?:한다|함|하며|합니다)?\.?$"), ""),
    (re.compile(r"\s*(?:되어야|되여야)\s*(?:한다|함)?\.?$"), ""),
    (re.compile(r"\s*(?:받아야|두어야|갖추어야|있어야)\s*(?:한다|함)?\.?$"), ""),
    (re.compile(r"(?:이어야|여야)\s*(?:한다|함)?\.?$"), ""),
    (re.compile(r"(?:으로|로)?\s*(?:할|될)\s*것\.?$"), ""),
    (re.compile(r"(?:이|가)?\s*일\s*것\.?$"), ""),
    (re.compile(r"\s*(?:한다|합니다)\.?$"), ""),
    (re.compile(r"\s+함\.?$"), ""),
    # «가입함» loses its ending; a noun that ends in 함 keeps it («포함», «명함», «보관함»)
    (re.compile(r"(?<![포명])(?<!보관)(?<!사물)(?<!우편)(?<!구급)(?<!수거)(?<!건의)(?<!분리)함\.?$"), ""),
]
# a prohibition keeps its sense: «야간에는 행진하지 아니하여야 한다» -> «야간에 행진 금지»
_NEG_TITLE = [
    re.compile(r"^(?P<n>.+?)\s*(?:을|를)?\s*하지\s*(?:아니하여야|않아야|아니할|아니한다|않는다|말아야|말)\s*(?:한다|함|합니다|것)?\.?$"),
    re.compile(r"^(?P<n>.+?)\s*(?:을|를)?\s*(?:하여서는|해서는|하면)\s*(?:아니|안)\s*(?:된다|됨|됩니다|될\s*것)\.?$"),
    re.compile(r"^(?P<n>.+?)\s*(?:을|를)?\s*할\s*수\s*없(?:다|음|습니다)\.?$"),
]
_CUT_TITLE = re.compile(r"(?:아니|않아야|않|하지|말아야)$")
_STOP = {"하여야", "한다", "해야", "있는", "경우", "해당", "등", "및", "또는", "것", "위한", "대한", "따라", "모든", "각", "이상",
         "이하", "이내", "미만", "초과", "있어야", "하며", "하고", "받아야", "두어야", "제출", "확인", "기준", "관련", "필요",
         "사항", "여부", "포함", "통해", "대해", "위해", "할", "갖출", "하여", "그", "이", "수", "명", "원", "시간", "일",
         "회", "명당", "인당", "최소", "최대", "총", "전원", "모두", "반드시", "별도", "다음", "같이", "억", "천만", "백만",
         "십만", "만", "천", "이상이어야", "이하여야"}


_VERB_END = re.compile(r"(?<=[가-힣]{2})(?:하여야|해야|하여|하고|한다|하는|할|되어야|되는|이어야)$")


def _strip_particle(w: str) -> str:
    return _PARTICLE.sub("", w)


def make_title(text: str) -> str:
    """A clause shortened to a noun phrase of at most MAX_TITLE characters («참가자 전원은 배상책임보험에 가입하여야
    한다» -> «참가자 전원 배상책임보험 가입»)."""
    t = re.split(r"(?<=[다함음것])\.\s|\.\s*$", text.strip(), maxsplit=1)[0].strip()
    t = _MARKER.sub("", t)
    neg = next((m for m in (pat.match(t) for pat in _NEG_TITLE) if m), None)
    if neg:
        t = f"{neg.group('n').strip()} 금지"
    else:
        for pat, rep in _ENDINGS:
            t2 = pat.sub(rep, t).strip()
            if t2 != t:
                t = t2
                break
    if _CUT_TITLE.search(t):  # an ending cut in the middle of a negation: the clause as written
        whole = _MARKER.sub("", text.strip()).rstrip(".")
        return whole if len(whole) <= MAX_TITLE else whole[:MAX_TITLE - 1].rstrip() + "…"
    t = re.sub(r"([가-힣]{2,})(?:하여|하고)\s", r"\1 ", t)
    words = [_strip_particle(w) for w in t.split()]
    t = " ".join(w for w in words if w)
    if len(t) <= MAX_TITLE:
        return t or text[:MAX_TITLE]
    cut = t[:MAX_TITLE - 1]
    if " " in cut:
        cut = cut[:cut.rfind(" ")]
    return cut.rstrip(" ,·") + "…"


def key_words(text: str, limit: int = 5) -> list[str]:
    """Up to `limit` key words of a clause (index.word_tokens: the whole words, particles taken off, a stop list
    and numbers left out), in the order they appear."""
    whole = set(re.findall(r"[가-힣]+|[A-Za-z]+|\d+", (text or "").lower()))
    out: list[str] = []
    for w in index.word_tokens(text):
        if w not in whole:
            continue
        w = _VERB_END.sub("", _strip_particle(w))
        if len(w) < 2 or w.isdigit() or w in _STOP or w in out:
            continue
        out.append(w)
        if len(out) >= limit:
            break
    return out


def _doc_keys(text: str) -> list[str]:
    """Built-in document types a text names (by their labels, short tags or classification key words)."""
    flat = _flat(text)
    out = []
    for d in DocType:
        if d is DocType.OTHER:
            continue
        words = [DOC_TYPE_LABELS[d], *dict(classify._TYPE_KEYWORDS).get(d, ())]  # noqa: SLF001
        if any(_flat(w) and _flat(w) in flat for w in words):
            out.append(d.value)
    return out


_RATIO = re.compile(r"(?P<per>[가-힣]+(?:\s*인원)?)?\s*(?P<n>\d+)\s*명\s*당\s*(?P<of>[가-힣]+)?\s*(?P<k>\d+)\s*명"
                    r"(?:\s*이상)?(?:\s*의)?\s*(?P<after>[가-힣]+)?")
_LIMIT = re.compile(r"(?P<num>\d[\d,]*(?:\.\d+)?)\s*(?P<unit>명|시간|일|회|%)\s*(?P<side>이상|이하|이내|미만|초과)")
_MONEY_SIDE = re.compile(r"\s*(?P<side>이상|이하|이내|미만|초과)")
_PAPER = re.compile(r"(?P<paper>(?:[가-힣A-Za-z]+\s){0,2}(?:[가-힣]*(?:서|증빙|증명|사본|명단|목록|대장|자료)|[가-힣]{2,}표))"
                    r"(?:\s*사본)?\s*(?:을|를|의)?\s*(?:\d+\s*부\s*)?(?:제출|첨부|구비|비치)")
# «행사 장소에서 비치», «문서로서 제출»: a word ending in 서 that is no paper
_NOT_PAPER = re.compile(r"(?:에서|로서|면서|여서|해서|아서|어서|고서|에게서)$")


def _paper_phrase(text: str) -> str:
    """The paper a clause says to submit («보험 가입증명서를 제출» -> «보험 가입증명서»), or «». The paper word is
    a noun (never «…에서», «…로서»), and the words before it belong to its name only up to the last one that carries
    a particle («운영 기관은 참가자 명단을 제출» -> «참가자 명단»)."""
    for p in _PAPER.finditer(text or ""):
        words = p.group("paper").split()
        if not words or _NOT_PAPER.search(words[-1]):
            continue
        keep: list[str] = []
        for w in reversed(words[:-1]):
            if _PARTICLE.search(w) or _NOT_PAPER.search(w):
                break
            keep.insert(0, w)
        return " ".join([*keep, words[-1]])
    return ""
_SYNONYMS = {"참가자": ["참가 인원", "참가자"], "참가인원": ["참가 인원"], "운영요원": ["운영요원 수", "운영요원"],
             "안전요원": ["안전요원 수", "안전요원"], "책임자": ["현장 책임자"], "현장책임자": ["현장 책임자"]}
_NOT_LABEL = re.compile(r"^(?:\d*인당|\d*명당|최소|최대|총|각|전원|모두|이상|이하|적어도)$")


def _label_before(text: str, pos: int) -> list[str]:
    """The noun phrase right before a number (at most two Hangul words, particles taken off)."""
    words = re.findall(r"[가-힣A-Za-z]+", text[:pos])
    picked: list[str] = []
    for w in reversed(words[-4:]):
        w = _strip_particle(w)
        if _NOT_LABEL.match(w) or w in _STOP:
            if picked:
                break
            continue
        picked.insert(0, w)
        if len(picked) == 2:
            break
    return [" ".join(picked)] if picked else []


def _syn(word: str) -> list[str]:
    return _SYNONYMS.get(_flat(word), [word])


NUMBER_WHY = "숫자 기준을 정하지 못해 AI 판단으로 넣었습니다 · 항목을 열어 확인 방법과 기준값을 직접 정하세요"
_PHRASE = re.compile(r"\d[\d,.]*\s*(?:(?:억|천만|백만|십만|만|천|백)\s*)*(?:명|인|시간|일|회|%|년|개월|주|분|원)(?!당)")
# «20명 이상인 경우 …» is a condition, «7일 이내에 보고» a deadline: neither is a count to compare
_CONDITION = re.compile(r"\s*(?:인|일)\s*(?:경우|때)|\s*이면|\s*부터|\s*에(?:는|도)?(?![가-힣])")
_PROHIBIT = re.compile(r"(?:할|될)\s*수\s*없|아니\s*된다|안\s*된다|하지\s*(?:아니|않|말)|금지|못\s*한다")
_EITHER = re.compile(r"또는|이거나|혹은")
_TIME_WORD = re.compile(r"^(?:연|월|주|일|년|매년|매월|매주|매일|연간|월간|주간|최근|분기|반기|학기)(?:\s|$)"
                        r"|(?:로부터|부터|이후|이전|개시|종료)$")
_NOT_NOUN = re.compile(r"(?:하여야|해야|한다|하여|하고|하며|하는|둔다|두어야|된다|되어야|배치|확보|동행|이상|이하)$")
_NOT_SUBJECT = {"배치", "기준", "인원", "수", "경우", "확보"}


def _noun(word: str | None) -> str:
    """A counted person named by a ratio clause («운영요원을» -> «운영요원»), or «» for a verb or a particle."""
    w = _strip_particle(word or "")
    if len(re.findall(r"[가-힣]", w)) < 2 or w in _STOP or _NOT_NOUN.search(w):
        return ""
    return w


def _subject_before(text: str, pos: int) -> str:
    """The subject a ratio is stated about when no noun stands between «N명당» and «M명»: «운영요원은 참가자 50명당 1명
    이상 배치», «운영요원 배치: 참가자 50명당 1명 이상»."""
    for w in reversed(re.findall(r"[가-힣]+", text[:pos])):
        w = _strip_particle(w)
        if w in _NOT_SUBJECT:
            continue
        return _noun(w)
    return ""


def _label_ok(label: list[str]) -> bool:
    """A label a number can be looked up by: two Hangul letters at least and no word of time («연 2회», «최근 3년»)."""
    w = label[0] if label else ""
    return len(re.findall(r"[가-힣]", w)) >= 2 and not _TIME_WORD.search(w)


def _number_plan(text: str) -> tuple[tuple[str, dict[str, Any]] | None, str | None]:
    """(a number check a clause states, None), or (None, why) when the clause states a number limit that cannot be
    turned into one check without guessing: a condition («20명 이상인 경우»), a deadline («7일 이내에»), a prohibition,
    an alternative («또는»), several number phrases, a strict limit («미만», «초과»), a ratio whose counted person is
    not named, a label that is a word of time. (None, None): the clause states no number limit."""
    r = _RATIO.search(text)
    lim = _LIMIT.search(text)
    money = checks.find_money(text)
    side = _MONEY_SIDE.match(text[money[3]:]) if money else None
    if not (r or lim or (money and side)):
        return None, None
    if _EITHER.search(text) or _PROHIBIT.search(text):
        return None, NUMBER_WHY
    if r:
        n, k = int(r.group("n")), int(r.group("k"))
        per = _strip_particle(r.group("per") or "")
        of = _noun(r.group("of")) or _noun(r.group("after")) or _subject_before(text, r.start())
        if per and of and of != per and k and n % k == 0 and per not in _STOP:
            return ("ratio_at_least", {"of": _syn(of), "per": _syn(per), "per_count": n // k}), None
        return None, NUMBER_WHY
    if len(_PHRASE.findall(text)) > 1:
        return None, NUMBER_WHY
    if money and side:
        after = text[money[3] + side.end():]
        if side.group("side") not in ("이상", "이하", "이내") or _CONDITION.match(after):
            return None, NUMBER_WHY
        label = _label_before(text, money[2])
        per_person = re.search(r"([가-힣]+)?\s*\d+\s*(?:인|명)\s*당\s*$", text[:money[2]])
        if per_person:  # «참가자 1인당 1억 원 이상의 배상책임보험»: the amount belongs to what follows, not to «참가자»
            named = re.match(r"\s*의\s*([가-힣]+)", after)
            if named and _noun(named.group(1)):
                label = [_noun(named.group(1))]
            elif not re.search(r"(?:은|는|이|가)$", per_person.group(1) or ""):
                return None, NUMBER_WHY
        if not _label_ok(label):
            return None, NUMBER_WHY
        kind = "number_at_least" if side.group("side") == "이상" else "number_at_most"
        return (kind, {"label": label, "value": money[0], "unit": "원"}), None
    if lim:
        if lim.group("side") not in ("이상", "이하", "이내") or _CONDITION.match(text[lim.end():]):
            return None, NUMBER_WHY
        label = _label_before(text, lim.start())
        if not _label_ok(label):
            return None, NUMBER_WHY
        value = float(lim.group("num").replace(",", ""))
        kind = "number_at_least" if lim.group("side") == "이상" else "number_at_most"
        return (kind, {"label": label, "value": int(value) if value.is_integer() else value,
                       "unit": lim.group("unit")}), None
    return None, None


def _number_spec(text: str) -> tuple[str, dict[str, Any]] | None:
    """A number check a clause states: (kind, params), or None (see _number_plan)."""
    return _number_plan(text)[0]


def _clause_key(text: str) -> str:
    """What a clause is known by across packs: its text as far as «기준 원문» keeps it (MAX_SOURCE), spaces out."""
    return _flat((text or "")[:MAX_SOURCE])


@dataclass
class Draft:
    """What the items of a pack are being drawn into: ids taken, area letters, named papers."""

    known: dict[str, str]                   # clause key (_clause_key) -> id it had in an earlier pack
    taken: set[str] = field(default_factory=set)
    # ids the earlier packs use: a new clause is numbered above them, so the id of a clause the revised standards
    # dropped is never given to another clause
    reserved: set[str] = field(default_factory=set)
    letters: dict[str, str] = field(default_factory=dict)
    doc_names: dict[str, dict[str, Any]] = field(default_factory=dict)
    kept: dict[str, str] = field(default_factory=dict)   # flat clause text -> the earlier id it keeps here

    def reserve(self, texts: list[str]) -> None:
        """First pass: a clause read again keeps its earlier id (the first clause of that text, when the id is free)."""
        self.reserved |= set(self.known.values())
        for t in texts:
            key = _clause_key(t)
            old = self.known.get(key)
            if old and old not in self.taken and key not in self.kept:
                self.kept[key] = old
                self.taken.add(old)

    def new_id(self, area: str, text: str) -> str:
        old = self.kept.pop(_clause_key(text), None)
        if old:
            return old
        nid = _next_id(_area_letter(area, self.letters), self.taken | self.reserved)
        self.taken.add(nid)
        return nid

    def paper(self, phrase: str) -> str:
        """The doc key of a paper a clause names: a built-in type when its words name one, else a `doc_names`
        entry (one per label)."""
        keys = _doc_keys(phrase)
        if keys:
            return keys[0]
        label = re.sub(r"\s*(?:사본|원본|\d+\s*부)$", "", _clean(phrase)).strip()[:30] or phrase[:30]
        for k, e in self.doc_names.items():
            if _flat(e["label"]) == _flat(label):
                return k
        key = f"named_{len(self.doc_names) + 1}"
        self.doc_names[key] = {"label": label, "keywords": [label]}
        return key


_VAGUE_PAPER = {"자료", "서류", "관련자료", "관련서류", "증빙자료", "증빙서류", "제출서류", "기타자료", "해당없음", "없음",
                "해당사항없음"}


def _paper_ok(phrase: str) -> bool:
    """A paper name worth looking for: two Hangul letters at least and not a word for «any paper»."""
    f = _flat(phrase)
    return len(re.findall(r"[가-힣]", f)) >= 2 and f not in _VAGUE_PAPER


def _docs_from(text: str, draft: Draft) -> list[str]:
    keys: list[str] = []
    for part in re.split(r"[,，/·\n]|\s및\s", text or ""):
        part = part.strip()
        if part and (_doc_keys(part) or _paper_ok(part)):
            k = draft.paper(part)
            if k not in keys:
                keys.append(k)
    return keys


def _template_item(c: Clause, item: dict[str, Any], draft: Draft) -> str | None:
    """Fill `item` from a template row (deterministic). Returns a problem text or None."""
    words = [w.strip() for w in re.split(r"[,，\n]", c.words) if w.strip()]
    docs = _docs_from(c.docs, draft) if c.docs else []
    if docs:
        item["docs"] = docs
    method = _flat(c.method)
    if method == _flat("내용 있음"):
        item.update(method="check", check="text_present",
                    params={"any": words or key_words(c.text)} | ({"docs": docs} if docs else {}))
        return None
    if method == _flat("서류 있음"):
        if not docs:
            return "서류 있음인데 관련 서류가 비어 있어 AI 판단으로 넣었습니다 · 관련 서류를 적으세요"
        item.update(method="check", check="doc_present", params={"doc": docs[0]}, docs=docs[:1])
        return None
    if method == _flat("숫자 기준"):
        ratio = re.search(r"(\d+)\s*명\s*당\s*(\d+)\s*명", c.value or "")
        if ratio:  # «50명당 1명»: 찾을 말 «운영요원 / 참가 인원» (who is counted / per whom)
            n, k = int(ratio.group(1)), int(ratio.group(2))
            groups = [g.strip() for g in re.split(r"[/／]", c.words) if g.strip()]
            if len(groups) != 2:
                groups = words[:2] if len(words) == 2 else []
            if len(groups) == 2 and k and n % k == 0:
                item.update(method="check", check="ratio_at_least",
                            params={"of": [w.strip() for w in groups[0].split(",") if w.strip()],
                                    "per": [w.strip() for w in groups[1].split(",") if w.strip()],
                                    "per_count": n // k} | ({"docs": docs} if docs else {}))
                return None
            return "비율 기준의 찾을 말을 «운영요원 / 참가 인원»처럼 두 묶음으로 적으세요 · AI 판단으로 넣었습니다"
        m = re.search(r"(\d[\d,]*(?:\.\d+)?)\s*(명|시간|일|회|%)?\s*(이상|이하|이내)?", c.value or "")
        money = checks.find_money(c.value or "")
        side = re.search(r"이상|최소|이하|이내|최대|미만|초과", c.value or "")
        if money and "원" in (c.value or ""):
            value, unit = money[0], "원"
        elif m and m.group(2):
            v = float(m.group(1).replace(",", ""))
            value, unit = (int(v) if v.is_integer() else v), m.group(2)
        else:
            return "숫자 기준의 기준값을 읽지 못해 AI 판단으로 넣었습니다 · 기준값에 숫자와 단위를 적으세요(예: 20명 이상)"
        if not words:
            return "숫자 기준의 찾을 말이 비어 있어 AI 판단으로 넣었습니다 · 숫자 옆에 적힌 말을 찾을 말에 적으세요"
        if side is None or side.group(0) in ("미만", "초과"):
            # a limit read the wrong way round passes what it should stop: never guessed
            return ("숫자 기준의 기준값에 «이상»이나 «이하»가 없어 AI 판단으로 넣었습니다 · 기준값에 이상·이하를 함께 "
                    "적으세요(예: 20명 이상)")
        kind = "number_at_most" if side.group(0) in ("이하", "이내", "최대") else "number_at_least"
        item.update(method="check", check=kind,
                    params={"label": words, "value": value, "unit": unit} | ({"docs": docs} if docs else {}))
        return None
    if words:
        item["evidence"] = words[:5]
    if method and method != _flat("AI 판단"):
        return f"확인 방법({c.method})을 읽지 못해 AI 판단으로 넣었습니다 · 네 가지 확인 방법 가운데 하나를 고르세요"
    return None


def clause_item(c: Clause, draft: Draft) -> tuple[dict[str, Any], str | None]:
    """An item drawn from a clause (`reviewed: false`) and a problem text when part of it was not understood."""
    title = c.text[:80] if c.template else make_title(c.text)
    basis = c.basis or c.where
    listed = _docs_from(c.docs, draft) if (c.docs and not c.template) else []
    item: dict[str, Any] = {
        "id": draft.new_id(c.area, c.text), "area": c.area, "basis": f"{Path(c.file).stem} {basis}".strip(),
        "title": title, "method": "model", "question": QUESTION + c.text[:300], "evidence": key_words(c.text),
        "docs": listed or _doc_keys(c.text) or list(checks.BUILTIN_TYPES), "enabled": True, "reviewed": False,
        "source": {"file": c.file, "page": c.page, "text": c.text[:MAX_SOURCE]},
    }
    if c.template:
        why = _template_item(c, item, draft)
    else:
        why = None
        hint = " ".join(x for x in (c.value, c.text) if x)
        spec, why = _number_plan(hint)
        if spec:
            docs = listed or _doc_keys(c.text)
            params = spec[1] | ({"docs": docs} if docs else {})
            item.update(method="check", check=spec[0], params=params)
        else:
            paper = _paper_phrase(c.text)
            if paper and len(_flat(paper)) >= 3 and (_doc_keys(paper) or _paper_ok(paper)):
                key = draft.paper(paper)
                item.update(method="check", check="doc_present", params={"doc": key}, docs=[key])
            elif listed and re.search(r"제출|구비|첨부|서류\s*(?:확인|여부)", f"{c.method} {c.text}"):
                # a criteria table row whose method says the paper is checked: the paper of its 제출 서류 column
                item.update(method="check", check="doc_present", params={"doc": listed[0]}, docs=listed[:1])
    if item.get("method") == "check":
        item.pop("question", None)
        bad = checks.problem(item, draft.doc_names)
        if bad:  # a proposal the check cannot use: back to a model question
            for k in ("check", "params"):
                item.pop(k, None)
            item.update(method="model", question=QUESTION + c.text[:300])
            why = why or f"확인 방법을 정하지 못해 AI 판단으로 넣었습니다 · {bad}"
    if c.ocr:
        why = why or SCANNED_WHY
    return item, why


def _known_ids() -> dict[str, str]:
    """Clause text -> its id in the packs already here (the newest pack first): the same clause read again keeps
    its id."""
    out: dict[str, str] = {}
    order = []
    for pid in list_ids():
        try:
            order.append((-(read_meta(pid).get("created_at") or 0), pid))
        except PackError:
            continue
    for _, pid in sorted(order):
        try:
            for it in read_table(pid)["items"]:
                text = _source_text(it) if isinstance(it, dict) else ""
                if text and it.get("id"):
                    out.setdefault(_clause_key(text), str(it["id"]))
        except PackError:
            continue
    return out


def _yaml_table(path: Path) -> dict[str, Any] | None:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError):
        return None
    if isinstance(data, dict) and isinstance(data.get("items"), list):
        return data
    return None


_TEXT_FIELDS = ("area", "basis", "question", "topic", "request")


def _base_problem(base: dict[str, Any]) -> str | None:
    """What makes a dropped .yaml criteria table unusable, in Korean naming the item and the field, or None. Every
    path of the judge and of the criteria screen relies on these shapes; judge.check_table checks the rest (check
    params, scope, duplicate ids)."""
    names = base.get("doc_names")
    if names is not None and not isinstance(names, dict):
        return "doc_names(서류 이름)는 «열쇠: {label, keywords}» 꼴로 적으세요"
    req = base.get("required_docs")
    if req is not None and not (isinstance(req, list) and all(isinstance(r, str) for r in req)):
        return "required_docs(필수 서류)는 서류 이름 목록으로 적으세요(예: [plan, insurance])"
    for n, it in enumerate(base.get("items") or [], 1):
        if not isinstance(it, dict):
            return f"{n}번째 항목을 «id: …, title: …, method: …» 꼴로 적으세요"
        iid = it.get("id")
        if not isinstance(iid, str) or not ITEM_ID.match(iid):
            return (f"{n}번째 항목의 번호(id)를 영문·숫자·«-»·«_» 16자 안으로 적으세요(예: A-01). 번호가 없거나 "
                    f"다른 글자가 있으면 화면에서 그 항목을 고칠 수 없습니다")
        if not isinstance(it.get("title"), str) or not it["title"].strip():
            return f"{iid} 항목의 확인 항목 이름(title)을 글로 적으세요"
        if it.get("method") not in ("model", "check", "rule"):
            return f"{iid} 항목의 판정 방식(method)을 model·check·rule 가운데 하나로 적으세요"
        if it.get("method") == "rule" and not (isinstance(it.get("rule"), str) and it["rule"].strip()):
            return f"{iid} 항목의 규칙 이름(rule)을 적으세요"
        for k in _TEXT_FIELDS:
            if it.get(k) is not None and not isinstance(it[k], str):
                return f"{iid} 항목의 {k} 값을 글로 적으세요"
        for k in ("evidence", "docs"):
            if it.get(k) is not None and not (isinstance(it[k], list) and all(isinstance(x, str) for x in it[k])):
                return f"{iid} 항목의 {k} 값을 낱말 목록으로 적으세요(예: [보험, 가입])"
        src = it.get("source")
        if src is not None and not (isinstance(src, dict) and isinstance(src.get("text", ""), str)):
            return f"{iid} 항목의 source(기준 원문)를 «file: …, page: …, text: …» 꼴로 적으세요"
        if it.get("params") is not None and not isinstance(it["params"], dict):
            return f"{iid} 항목의 params(확인 조건)를 «이름: 값» 꼴로 적으세요"
    return None


def _mask(v: Any) -> Any:
    return pii.mask_contacts(v)[0] if isinstance(v, str) else v


def _masked_item(it: dict[str, Any]) -> dict[str, Any]:
    """An item of a dropped .yaml table with contact data masked in its text, as every drawn clause is (_clean):
    the table is kept and sent to the local model like any other."""
    out = dict(it)
    for k in ("title", *_TEXT_FIELDS):
        if isinstance(out.get(k), str):
            out[k] = _mask(out[k])
    if isinstance(out.get("evidence"), list):
        out["evidence"] = [_mask(w) for w in out["evidence"]]
    if isinstance(out.get("source"), dict):
        out["source"] = {**out["source"], "text": _mask(out["source"].get("text", ""))} \
            if "text" in out["source"] else dict(out["source"])
    return out


_DEVICE = re.compile(r"^(?:CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9])$", re.IGNORECASE)


def _sha(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _safe_name(name: str, used: set[str]) -> str:
    base = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", Path(name).name).strip(" .") or "기준문서"
    stem, suf = Path(base).stem, Path(base).suffix
    if _DEVICE.match(stem):  # a Windows device name is no file
        stem = f"_{stem}"
        base = stem + suf
    n, out = 1, base
    while out.lower() in used:
        n += 1
        out = f"{stem}_{n}{suf}"
    used.add(out.lower())
    return out


def build_draft(paths: list[str | Path], title: str = "") -> dict[str, Any]:
    """Build a criteria pack from standards files (not applied): copies in `sources/`, items drawn as the module
    docstring says, problems listed. Returns {pack: summary, problems}."""
    paths = [Path(p) for p in paths]
    if not paths:
        raise PackError("기준 문서를 끌어다 놓거나 고르세요.", 400, "empty")
    pid = store.new_id("pk_")
    try:
        return _build(pid, paths, title)
    except BaseException:
        shutil.rmtree(packs_dir() / pid, ignore_errors=True)  # no half-built pack stays behind
        raise


def _build(pid: str, paths: list[Path], title: str) -> dict[str, Any]:
    d = packs_dir() / pid
    src = d / "sources"
    with _lock, tempfile.TemporaryDirectory(prefix="da_pack_") as tmp:
        notes: list[dict[str, str]] = []
        files = classify.unpack(paths, Path(tmp), notes)  # zip files and folders too; junk skipped
        if len(files) > MAX_FILES:
            raise PackError(f"기준 문서가 너무 많습니다. 한 번에 {MAX_FILES}개까지 넣으세요.", 400, "invalid")
        if not files:
            raise PackError("넣은 파일에서 기준 문서를 찾지 못했습니다. 한글·PDF·워드·엑셀 파일을 넣으세요.", 400, "empty")
        src.mkdir(parents=True, exist_ok=True)
        used: set[str] = set()
        copies: list[Path] = []
        for f in files:
            if f.path.stat().st_size > MAX_FILE_BYTES:
                notes.append({"rel_path": f.rel_path, "reason": "파일이 너무 큽니다(50MB 넘음). 나누어 넣으세요."})
                continue
            dst = src / _safe_name(f.path.name, used)
            shutil.copyfile(f.path, dst)
            copies.append(dst)
    problems: list[dict[str, Any]] = [{"file": Path(n.get("rel_path") or "").name, "page": 1, "text": "",
                                       "why": n.get("reason") or "파일을 읽지 못했습니다"} for n in notes]
    base: dict[str, Any] | None = None
    clauses: list[Clause] = []
    sources: list[dict[str, Any]] = []
    engine = [p for p in copies if p.suffix.lower() in kordoc_bridge.SUPPORTED_EXT and p.suffix.lower() != ".xlsx"]
    parsed: dict[str, Any] = {}
    if engine:
        try:
            parsed = kordoc_bridge.parse_many(engine)
        except (kordoc_bridge.KordocUnavailable, OSError):
            for p in engine:
                problems.append({"file": p.name, "page": 1, "text": "",
                                 "why": "문서 엔진이 없어 이 파일을 읽지 못했습니다 · 프로그램을 다시 설치한 뒤 다시 넣으세요"})
    for p in copies:
        ext = p.suffix.lower()
        pages = 0
        if ext in (".yaml", ".yml"):
            table = _yaml_table(p)
            if table is None:
                problems.append({"file": p.name, "page": 1, "text": "",
                                 "why": "기준표 파일(yaml)을 읽지 못했습니다 · 확인 항목(items)이 있는 기준표인지 확인하세요"})
            elif base is None:
                bad = _base_problem(table)
                if bad:
                    raise PackError(f"넣은 기준표({p.name})를 쓸 수 없습니다. {bad}. 파일을 고친 뒤 다시 넣으세요.", 400,
                                    "invalid")
                base = table
            else:
                problems.append({"file": p.name, "page": 1, "text": "",
                                 "why": "기준표 파일(yaml)은 하나만 넣을 수 있습니다 · 첫 파일만 썼습니다"})
        elif ext == ".xlsx":
            try:
                cut: list[str] = []
                sheets = read_xlsx(p, cut=cut)
                got, why = _sheet_clauses(sheets, p.name)
                clauses += got
                problems += why
                pages = len(sheets)
                for name in cut:
                    problems.append({"file": p.name, "page": 1, "text": "",
                                     "why": f"{name or '표'} 시트는 2000행·40열까지만 읽었습니다 · 그 뒤 내용은 파일을 "
                                            f"나누어 넣으세요"})
            except (zipfile.BadZipFile, KeyError, ET.ParseError, ValueError, OSError):
                problems.append({"file": p.name, "page": 1, "text": "",
                                 "why": "엑셀 파일을 읽지 못했습니다 · 엑셀에서 열어 다시 저장한 뒤 넣으세요"})
        elif ext == ".csv":
            try:
                got, why = _sheet_clauses([("", read_csv(p))], p.name)
                clauses += got
                problems += why
                pages = 1
            except (OSError, csv.Error, ValueError):
                problems.append({"file": p.name, "page": 1, "text": "",
                                 "why": "표 파일(csv)을 읽지 못했습니다 · 엑셀에서 열어 xlsx로 저장한 뒤 넣으세요"})
        elif ext in (".txt", ".md"):
            from .models import Block

            text = decode_text(p.read_bytes())
            if "\ufffd" in text:
                problems.append({"file": p.name, "page": 1, "text": "",
                                 "why": "글자를 읽지 못했습니다 · 메모장에서 UTF-8로 저장한 뒤 다시 넣으세요"})
                text = ""
            lines = text.split("\n")
            blocks = [Block(page=1, seq=i, kind="heading" if ln.lstrip().startswith("#") else "paragraph",
                            text=ln.lstrip("# ").strip()) for i, ln in enumerate(lines, 1) if ln.strip()]
            clauses += _line_clauses(blocks, p.name)
            pages = 1
        elif str(p) in parsed:
            pd = parsed[str(p)]
            if not pd.ok:
                problems.append({"file": p.name, "page": 1, "text": "",
                                 "why": "파일을 읽지 못했습니다 · 암호나 손상이 없는 파일로 다시 넣으세요"})
            else:
                got, why = _parsed_clauses(pd, p.name)
                clauses += got
                problems += why
                pages = int(pd.page_count or 0)
        elif ext not in (".yaml", ".yml"):
            problems.append({"file": p.name, "page": 1, "text": "",
                             "why": "읽을 수 없는 파일 형식입니다 · 한글·PDF·워드·엑셀·yaml 파일을 넣으세요"})
        if ext not in (".yaml", ".yml") and not any(c.file == p.name for c in clauses) and \
                not any(x["file"] == p.name and "읽지 못" in x["why"] for x in problems):
            problems.append({"file": p.name, "page": 1, "text": "",
                             "why": "이 파일에서 확인 항목을 찾지 못했습니다 · 확인 항목 표나 번호 붙은 조항이 있는지 확인하세요"})
        sources.append({"name": p.name, "sha256": _sha(p), "pages": pages})

    draft = Draft(known=_known_ids())
    items: list[dict[str, Any]] = []
    if base is not None:  # a criteria table taken as is (ids, flags and fields as written)
        for it in base.get("items") or []:  # shapes checked by _base_problem: none is dropped
            draft.taken.add(str(it["id"]))
            items.append(_masked_item(it))
        for k, e in (base.get("doc_names") or {}).items():
            if isinstance(e, dict):
                draft.doc_names[k] = {**e, **({"label": _mask(e["label"])} if "label" in e else {}),
                                      **({"keywords": [_mask(w) for w in e["keywords"]]}
                                         if isinstance(e.get("keywords"), list) else {})}
    draft.reserve([c.text for c in clauses])
    for c in clauses:
        it, why = clause_item(c, draft)
        items.append(it)
        if why:
            problems.append({"file": c.file, "page": c.page, "text": c.text[:120], "why": why, "item": it["id"]})
    title = re.sub(r"\s+", " ", title or "").strip()[:60] or (Path(copies[0].name).stem if copies else "기준 묶음")
    if base is not None:
        required = list(base.get("required_docs") or [])
    else:  # the built-in papers the standards say must be submitted
        required = list(dict.fromkeys(i["params"]["doc"] for i in items if i.get("check") == "doc_present"
                                      and i["params"]["doc"] in checks.BUILTIN_TYPES))
    table: dict[str, Any] = {
        "id": f"pack_{pid}", "version": time.strftime("%Y%m%d-%H%M"), "title": title, "pack_id": pid,
        "default_threshold": (base or {}).get("default_threshold", 0.80),
        **({"applies_to": base["applies_to"]} if base is not None and base.get("applies_to") else {}),
        "required_docs": required, **({"doc_names": draft.doc_names} if draft.doc_names else {}),
        "items": items,
    }
    now = store.now()
    meta = {"id": pid, "title": title, "created_at": now, "updated_at": now, "sources": sources, "applied_at": None,
            "problems": problems}
    try:
        validate_table(table, strict=False, title=title)
    except PackError as e:
        raise PackError(f"넣은 기준표를 쓸 수 없습니다. {e}", 400, "invalid") from e
    _write_atomic(d / "table.yaml",
                  yaml.safe_dump(table, allow_unicode=True, sort_keys=False, width=1000).encode("utf-8"))
    _write_meta(pid, meta)
    store.audit("pack.created", None, pid, actor="reviewer", pack=pid, items=len(items), sources=len(sources),
                problems=len(problems))
    return {"pack": summary(pid, active_id()), "problems": problems}
