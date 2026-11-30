"""Application-screen autofill (신청 화면 자동 채우기) for the Edge side panel.

Matches extracted values to on-screen fields with probabilities
using a versioned field map table. Fills inputs only; login, submit and consent
controls are never touched. Every fill decision is written to the input log.

Flow (see extension/sidepanel.js):
  side panel scans the page (content script `DAFill.scan`)
    -> POST /api/autofill/match {case_id, page}
    -> `match(case_id, page)` returns one result per screen field
       {value, display, confidence, evidence, action fill|flag|leave_empty, note}
    -> content script `DAFill.fill({results})` writes values, marks flagged/empty fields
    -> POST /api/autofill/log (one row per field) + audit entry.

Confidence = field-to-key match confidence x extraction confidence.
  map hit (field map table for a known screen version)   0.99
  label similarity (unknown screen, label text)          <= 0.90
  model_judge.choose fallback                             the model's probability
Below the field's minimum the field stays empty. Masked personal data always stays empty.
"""

from __future__ import annotations

import difflib
import re
import secrets
import threading
import time
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit, urlunsplit

import yaml

from . import model_judge, store
from .config import APP_ROOT
from .models import DOC_TYPE_LABELS, DOC_TYPE_TAGS, FIELD_KEYS, RECORD_KEYS, DocType

FIELDMAP_DIR = APP_ROOT / "docassist" / "fieldmaps"   # bundle with the exe like criteria/

MAP_CONFIDENCE = 0.99
LABEL_CONFIDENCE = 0.90          # exact label / alias match on an unknown screen
LABEL_ACCEPT = 0.75              # minimum label similarity to consider a key at all
DEFAULT_MIN_CONFIDENCE = 0.80

# Preferred source when documents disagree: the application, then the plan.
DOC_PRIORITY = ["application", "plan", "schedule", "staffing", "insurance", "qualification", "safety", "other"]

# Unit shown after a count (models.FIELD_KEYS carries it, the review screens use the same one).
UNITS = {key: unit for key, (_label, _kind, unit) in FIELD_KEYS.items() if unit}

# Extra label wordings seen on application screens (label similarity channel).
ALIASES: dict[str, list[str]] = {
    "org_name": ["기관명", "운영 기관", "신청 기관", "기관 이름"],
    "application_kind": ["신청 구분", "신청 종류", "신청 유형"],
    "event_name": ["행사명", "행사 이름", "프로그램명", "프로그램 이름"],
    "event_type": ["행사 유형", "행사 형태", "운영 형태"],
    "period_start": ["행사 시작일", "행사 기간 시작", "시작일", "행사 시작"],
    "period_end": ["행사 종료일", "행사 기간 종료", "종료일", "행사 종료"],
    "target": ["참가 대상", "참여 대상", "대상"],
    "participants": ["참가 인원", "참여 인원", "참가자 수", "인원"],
    "venue": ["행사 장소", "장소", "운영 장소"],
    "staff_count": ["운영요원 수", "운영요원 인원", "운영요원"],
    "manager_contact": ["현장 책임자 연락처", "책임자 연락처", "현장 담당 연락처"],
    "manager_name": ["현장 책임자", "책임자", "현장 책임자 성명"],
    "insurance_joined": ["보험 가입", "보험 가입 여부", "보험"],
    "insurance_start": ["보장 시작일", "보험 시작일", "보장 기간 시작"],
    "insurance_end": ["보장 종료일", "보험 종료일", "보장 기간 종료"],
}

# Scanned control type -> value kinds that may go into it.
TYPE_KINDS = {
    "date": {"date"},
    "number": {"int"},
    "radio": {"bool"},
    "tel": {"pii", "text"},
    "email": {"pii", "text"},
}

# Controls that are never matched or filled. The escaped word is the usual Korean label of a
# one-time-code box (a code sent by text message).
PROTECT_WORDS = re.compile(
    r"로그인|아이디|비밀번호|패스워드|동의|약관|보안문자|\uc778\uc99d\ubc88\ud638"
    r"|login|password|passwd|consent|agree|captcha|(?<![a-z])otp(?![a-z])",
    re.I,
)
PROTECT_TYPES = {"password", "submit", "button", "reset", "image", "hidden", "checkbox"}

# Cross-document facts that hold on every screen (a field map entry may override them).
DEFAULT_COMPARE = {"participants": "staffing_basis"}
DEFAULT_CONFLICT_NOTES = {"participants": "확인 필요 · {doc}{josa} {value} 기준"}
DEFAULT_CHECKS = {"insurance_start": "covers_event", "insurance_end": "covers_event"}

store.register_schema(
    """
CREATE TABLE IF NOT EXISTS autofill_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id TEXT,
    case_id TEXT,
    page_url TEXT,                    -- scheme://host/path only (query and fragment dropped)
    fieldmap TEXT,
    selector TEXT,
    field_key TEXT,
    label TEXT,
    value TEXT,                       -- value written to the screen (never personal data)
    evidence_doc TEXT,                -- file name of the source document
    evidence_doc_id TEXT,
    evidence_page INTEGER,
    confidence REAL,
    action TEXT,                      -- fill | flag | leave_empty
    status TEXT,                      -- outcome reported by the content script
    note TEXT,
    actor TEXT,
    ts REAL
);
CREATE INDEX IF NOT EXISTS ix_autofill_log_case ON autofill_log(case_id, ts);
"""
)


# ---- small helpers -------------------------------------------------------------

def _norm(s: str | None) -> str:
    """Normalise a label or value for comparison: no spaces, punctuation or required marks."""
    s = (s or "").lower()
    s = re.sub(r"\(필수\)|필수|\*", "", s)
    return re.sub(r"[\s·ㆍ・.,:;/\-_()\[\]{}~]+", "", s)


def _josa(word: str, pair: tuple[str, str] = ("은", "는")) -> str:
    """Topic particle that fits the last syllable (배치표 -> 는, 행사 계획 -> 은)."""
    for ch in reversed(word.strip()):
        code = ord(ch)
        if 0xAC00 <= code <= 0xD7A3:
            return pair[0] if (code - 0xAC00) % 28 else pair[1]
        if ch.isdigit():
            return pair[0] if ch in "013678" else pair[1]
        if ch.isalpha():
            return pair[1]
    return pair[1]


def _kind(key: str | None) -> str:
    return FIELD_KEYS.get(key or "", ("", "text"))[1]


def _key_label(key: str | None) -> str:
    return FIELD_KEYS.get(key or "", (key or "", "text"))[0]


def _is_masked(value: str) -> bool:
    return "●" in (value or "")


def _parse_iso(value: str) -> date | None:
    m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", (value or "").strip())
    if not m:
        return None
    try:
        return date(int(m[1]), int(m[2]), int(m[3]))
    except ValueError:
        return None


def _kor_date(d: date, with_year: bool = True) -> str:
    return f"{d.year}. {d.month}. {d.day}." if with_year else f"{d.month}. {d.day}."


def _kor_range(a: date, b: date) -> str:
    """10. 14.~16. (same month) or 10. 30.~11. 2."""
    tail = f"{b.day}." if (a.year, a.month) == (b.year, b.month) else _kor_date(b, with_year=a.year != b.year)
    return f"{_kor_date(a, with_year=False)}~{tail}"


def display_value(key: str | None, value: str) -> str:
    """Human-readable form of a normalised value (dates 2026. 10. 14., counts 120명)."""
    kind = _kind(key)
    if kind == "date":
        d = _parse_iso(value)
        return _kor_date(d) if d else value
    if kind == "int":
        return f"{value}{UNITS.get(key or '', '')}"
    if kind == "bool":
        yes = value.lower() in ("true", "1", "y", "yes")
        if key == "insurance_joined":
            return "가입" if yes else "미가입"
        return "예" if yes else "아니요"
    return value


def _source(c: dict[str, Any]) -> str:
    stem = Path(c.get("filename") or "").stem or DOC_TYPE_LABELS.get(_doc_type(c), "문서")
    return f"{stem} {c.get('page') or 1}쪽"


def _doc_type(c: dict[str, Any]) -> DocType:
    try:
        return DocType(c.get("doc_type") or "other")
    except ValueError:
        return DocType.OTHER


def _doc_tag(c: dict[str, Any]) -> str:
    return DOC_TYPE_TAGS[_doc_type(c)]


def clean_url(url: str) -> str:
    """Keep scheme://host/path; drop query and fragment (they may carry personal data)."""
    try:
        p = urlsplit(url or "")
        return urlunsplit((p.scheme, p.netloc, p.path, "", ""))[:500]
    except ValueError:
        return ""


# ---- field maps --------------------------------------------------------------

def load_fieldmaps(include_disabled: bool = False) -> list[dict[str, Any]]:
    out = []
    for p in sorted(FIELDMAP_DIR.glob("*.yaml")):
        with open(p, encoding="utf-8") as f:
            m = yaml.safe_load(f) or {}
        m.setdefault("id", p.stem)
        m.setdefault("fields", [])
        m["file"] = p.name
        if m.get("enabled", True) or include_disabled:
            out.append(m)
    return out


def find_fieldmap(page: dict[str, Any]) -> dict[str, Any] | None:
    """Pick the field map whose page signature matches the scanned page."""
    url = urlsplit(page.get("url") or "")
    for m in load_fieldmaps():
        sig = m.get("signature") or {}
        if sig.get("meta") and page.get("signature") == sig["meta"]:
            return m
        path_ok = bool(sig.get("path")) and url.path.rstrip("/") == str(sig["path"]).rstrip("/")
        host_ok = not sig.get("host") or url.hostname == sig["host"]
        title_ok = not sig.get("title_contains") or sig["title_contains"] in (page.get("title") or "")
        if path_ok and host_ok and title_ok:
            return m
    return None


def _selector_keys(f: dict[str, Any]) -> set[str]:
    keys = {f.get("selector") or ""}
    if f.get("id"):
        keys.add(f"#{f['id']}")
    if f.get("name"):
        keys |= {f'[name="{f["name"]}"]', f'input[name="{f["name"]}"]', f'select[name="{f["name"]}"]'}
    keys.discard("")
    return keys


def is_protected(f: dict[str, Any]) -> bool:
    """Login, password, consent and submit controls are never matched or filled."""
    if (f.get("type") or "").lower() in PROTECT_TYPES:
        return True
    text = " ".join(str(f.get(k) or "") for k in ("label", "name", "id", "autocomplete", "selector"))
    return bool(PROTECT_WORDS.search(text)) or (f.get("autocomplete") or "") in (
        "username", "current-password", "new-password", "one-time-code")


# ---- key resolution ------------------------------------------------------------

def _allowed_keys(ftype: str) -> list[str]:
    kinds = TYPE_KINDS.get(ftype)
    keys = [k for k, (_, kind, _unit) in FIELD_KEYS.items() if (kinds is None or kind in kinds) and k not in RECORD_KEYS]
    if ftype in ("text", "textarea", "select-one", "select", ""):
        keys = [k for k in keys if _kind(k) != "bool"] + (["insurance_joined"] if ftype.startswith("select") else [])
    return keys


def label_similarity(label: str, ftype: str = "text") -> tuple[str | None, float]:
    """Best FIELD_KEYS key for a screen label and its similarity (1.0 = exact label or alias)."""
    target = _norm(label)
    if not target:
        return None, 0.0
    best, best_score = None, 0.0
    for key in _allowed_keys(ftype):
        for name in [FIELD_KEYS[key][0], *ALIASES.get(key, [])]:
            n = _norm(name)
            score = 1.0 if n == target else difflib.SequenceMatcher(None, n, target).ratio()
            if score > best_score:
                best, best_score = key, score
    return best, best_score


def _model_choose(f: dict[str, Any]) -> tuple[str | None, float]:
    """Fallback: ask the local judge which key a field is. Never raises."""
    keys = [k for k in _allowed_keys((f.get("type") or "text").lower()) if _kind(k) != "pii"]
    labels = [FIELD_KEYS[k][0] for k in keys]
    question = f"신청 화면의 칸 «{f.get('label') or f.get('name') or f.get('id')}»에 들어갈 항목은 무엇입니까?"
    evidence = [f"칸 이름: {f.get('label') or ''}", f"칸 종류: {f.get('type') or ''}",
                f"name: {f.get('name') or ''}", f"안내 문구: {f.get('placeholder') or ''}"]
    try:
        choice, probs = model_judge.choose(question, labels + ["해당 없음"], evidence)
    except Exception:  # noqa: BLE001 - a model failure only means "no match"
        return None, 0.0
    if not choice or choice not in labels:
        return None, 0.0
    return keys[labels.index(choice)], float((probs or {}).get(choice, 0.5))


# ---- value selection -----------------------------------------------------------

def _priority(c: dict[str, Any]) -> tuple[int, float]:
    dt = _doc_type(c).value
    return (DOC_PRIORITY.index(dt) if dt in DOC_PRIORITY else len(DOC_PRIORITY), -(c.get("confidence") or 0.0))


def _value_norm(key: str, v: str) -> str:
    kind = _kind(key)
    if kind == "int":
        return re.sub(r"\D", "", v or "")
    if kind == "bool":
        return "true" if (v or "").lower() in ("true", "1", "y", "yes") else "false"
    return _norm(v)


def _candidate_view(c: dict[str, Any]) -> dict[str, Any]:
    masked = _kind(c["key"]) == "pii" or _is_masked(c["value"])
    return {
        "value": "" if masked else c["value"],
        "display": c["value"] if masked else display_value(c["key"], c["value"]),
        "doc_id": c.get("doc_id"), "filename": c.get("filename"), "doc_type": _doc_type(c).value,
        "page": c.get("page"), "source": _source(c), "confidence": c.get("confidence"),
    }


def _evidence(c: dict[str, Any]) -> dict[str, Any]:
    return {
        "doc_id": c.get("doc_id"), "filename": c.get("filename"), "doc_type": _doc_type(c).value,
        "doc_tag": _doc_tag(c), "page": c.get("page"), "source": _source(c),
        "snippet": (c.get("snippet") or "")[:200], "block_id": c.get("block_id"),
    }


def _conflict_note(template: str | None, other: dict[str, Any]) -> str:
    tag = _doc_tag(other)
    tpl = template or "확인 필요 · {doc}{josa} {value}"
    return tpl.format(doc=tag, josa=_josa(tag), value=display_value(other["key"], other["value"]))


# ---- transforms (normalised value -> what the screen control accepts) ----------

def _date_out(value: str, fmt: str) -> str | None:
    d = _parse_iso(value)
    if d is None:
        return None
    if fmt == "dot_date":
        return f"{d.year}.{d.month:02d}.{d.day:02d}"
    if fmt == "kor_date":
        return _kor_date(d)
    if fmt == "slash_date":
        return f"{d.year}/{d.month:02d}/{d.day:02d}"
    return d.isoformat()


def _guess_date_format(placeholder: str) -> str:
    p = placeholder or ""
    if re.search(r"\d{4}\.\s?\d{1,2}\.", p) or "yyyy.mm" in p.lower():
        return "dot_date"
    if re.search(r"\d{4}/\d{1,2}", p) or "yyyy/mm" in p.lower():
        return "slash_date"
    return "iso_date"


def _option_match(options: list[dict[str, Any]], wanted: list[str]) -> tuple[str | None, float]:
    best, best_score = None, 0.0
    for o in options:
        for cand in (o.get("text"), o.get("value")):
            n = _norm(cand)
            if not n:
                continue
            for w in wanted:
                wn = _norm(w)
                score = 1.0 if n == wn else difflib.SequenceMatcher(None, n, wn).ratio()
                if score > best_score:
                    best, best_score = str(o.get("value", "")), score
    return best, best_score


BOOL_WORDS = {"true": ["가입", "예", "있음", "해당", "Y", "yes"], "false": ["미가입", "아니요", "아니오", "없음", "해당 없음", "N", "no"]}


def transform(entry: dict[str, Any], f: dict[str, Any], key: str, value: str) -> tuple[str | None, float, str]:
    """Return (form value or None, factor applied to confidence, note when it fails)."""
    ftype = (f.get("type") or entry.get("type") or "text").lower()
    kind = _kind(key)
    name = entry.get("transform")
    if not name:
        if kind == "date":
            name = "iso_date" if ftype == "date" else _guess_date_format(f.get("placeholder") or "")
        elif kind == "int":
            name = "int"
        elif ftype.startswith("select"):
            name = "select_text"
        elif ftype == "radio":
            name = "bool_choice"
        else:
            name = "text"
    if name in ("iso_date", "dot_date", "kor_date", "slash_date"):
        out = _date_out(value, name)
        return (out, 1.0, "") if out else (None, 0.0, "날짜 형식을 읽지 못해 빈칸 유지 · 직접 입력")
    if name == "int":
        digits = re.sub(r"\D", "", value or "")
        return (digits, 1.0, "") if digits else (None, 0.0, "숫자를 읽지 못해 빈칸 유지 · 직접 입력")
    if name == "bool_choice":
        b = _value_norm("insurance_joined", value)
        choices = entry.get("choices") or {}
        options = f.get("options") or []
        if str(b) in choices:
            wanted = str(choices[str(b)])
            if not options or any(str(o.get("value")) == wanted for o in options):
                return wanted, 1.0, ""
        opt, score = _option_match(options, BOOL_WORDS[b])
        return (opt, 1.0, "") if opt is not None and score >= 0.99 else (None, 0.0, "선택지를 찾지 못해 빈칸 유지 · 직접 선택")
    if name == "select_text":
        options = [o for o in (f.get("options") or []) if str(o.get("value", "")) != ""]
        if not options:
            return None, 0.0, "선택지를 읽지 못해 빈칸 유지 · 직접 선택"
        wanted = [display_value(key, value), value]
        opt, score = _option_match(options, wanted)
        if opt is None or score < 0.8:
            return None, 0.0, "맞는 선택지가 없어 빈칸 유지 · 직접 선택"
        return opt, score, ""
    return value, 1.0, ""


# ---- checks across fields --------------------------------------------------------

def _first(values: dict[str, list[dict[str, Any]]], key: str) -> dict[str, Any] | None:
    cands = sorted(values.get(key, []), key=_priority)
    return cands[0] if cands else None


def _check_covers_event(key: str, value: str, values: dict[str, list[dict[str, Any]]]) -> str:
    """Insurance must cover the whole event period."""
    ps, pe = _first(values, "period_start"), _first(values, "period_end")
    a, b = (_parse_iso(ps["value"]) if ps else None), (_parse_iso(pe["value"]) if pe else None)
    d = _parse_iso(value)
    if not (a and b and d):
        return ""
    if (key == "insurance_end" and d < b) or (key == "insurance_start" and d > a):
        return f"확인 필요 · 행사일 {_kor_range(a, b)} 미포함"
    return ""


CHECKS: dict[str, Callable[[str, str, dict[str, list[dict[str, Any]]]], str]] = {
    "covers_event": _check_covers_event,
}


# ---- matching --------------------------------------------------------------------

def _result(f: dict[str, Any], **kw: Any) -> dict[str, Any]:
    base = {
        "selector": f.get("selector"), "label": f.get("label") or "", "type": (f.get("type") or "text").lower(),
        "field_key": None, "key_label": "", "method": "none", "match_confidence": 0.0,
        "value": "", "display": "", "confidence": 0.0, "min_confidence": DEFAULT_MIN_CONFIDENCE,
        "action": "leave_empty", "note": "", "evidence": None, "candidates": [],
        "attach": None, "missing_attachment": False,
    }
    base.update(kw)
    return base


def _match_file(f: dict[str, Any], entry: dict[str, Any] | None, docs: list[dict[str, Any]]) -> dict[str, Any]:
    want = (entry or {}).get("attach")
    if not want:
        label = _norm(f.get("label"))
        for dt in DocType:
            if dt is not DocType.OTHER and (_norm(DOC_TYPE_LABELS[dt]) in label or _norm(DOC_TYPE_TAGS[dt]) in label):
                want = dt.value
                break
    method = "map" if entry else ("label" if want else "none")
    conf = MAP_CONFIDENCE if entry else (LABEL_CONFIDENCE if want else 0.0)
    doc_label = DOC_TYPE_LABELS[DocType(want)] if want in {d.value for d in DocType} else (f.get("label") or "첨부")
    hit = next((d for d in docs if d.get("doc_type") == want), None) if want else None
    if hit:
        return _result(
            f, method=method, match_confidence=conf, confidence=conf, action="fill", display=f"{hit['filename']} · 첨부",
            note="", attach={"doc_id": hit["id"], "filename": hit["filename"], "doc_type": want},
            evidence={"doc_id": hit["id"], "filename": hit["filename"], "doc_type": want, "page": None,
                      "source": hit["filename"], "doc_tag": DOC_TYPE_TAGS[DocType(want)]},
        )
    return _result(f, method=method, match_confidence=conf, action="leave_empty", missing_attachment=True,
                   display="자료 없음", note=f"첨부 없음 · {doc_label} 자료 없음")


def match_field(f: dict[str, Any], entry: dict[str, Any] | None, values: dict[str, list[dict[str, Any]]],
                docs: list[dict[str, Any]], defaults: dict[str, Any] | None = None) -> dict[str, Any]:
    defaults = defaults or {}
    ftype = (f.get("type") or (entry or {}).get("type") or "text").lower()
    if ftype == "file":
        return _match_file(f, entry, docs)

    min_conf = float((entry or {}).get("min_confidence", defaults.get("min_confidence", DEFAULT_MIN_CONFIDENCE)))
    # 1. which key is this field?
    if entry and entry.get("key"):
        key, method, mconf = entry["key"], "map", float(defaults.get("map_confidence", MAP_CONFIDENCE))
    else:
        key, score = label_similarity(f.get("label") or "", ftype)
        method, mconf = "label", round(LABEL_CONFIDENCE * score, 3)
        if key is None or score < LABEL_ACCEPT:
            key, mconf = _model_choose(f)
            method = "model" if key else "none"
    if not key:
        return _result(f, min_confidence=min_conf, note="맞는 항목을 찾지 못해 빈칸 유지 · 직접 입력")

    common = {"field_key": key, "key_label": _key_label(key), "method": method, "match_confidence": mconf,
              "min_confidence": min_conf}
    cands = sorted(values.get(key, []), key=_priority)
    views = [_candidate_view(c) for c in cands]

    # 2. personal data is masked in the store: never type it, the person fills it in
    if _kind(key) == "pii" or any(_is_masked(c["value"]) for c in cands):
        return _result(f, **common, candidates=views, confidence=0.0,
                       display=f"후보 {len(cands)}개" if cands else "", note="확신 낮음 → 빈칸 유지 · 직접 입력",
                       evidence=_evidence(cands[0]) if cands else None)
    if not cands:
        return _result(f, **common, note="추출한 값 없음 · 직접 입력")

    best = cands[0]
    value_conf = 1.0 if best.get("confidence") is None else float(best["confidence"])
    form_value, factor, fail_note = transform(entry or {}, {**f, "type": ftype}, key, best["value"])
    confidence = round(mconf * value_conf * factor, 2)
    common.update(candidates=views, evidence=_evidence(best), display=display_value(key, best["value"]),
                  confidence=confidence)
    if form_value is None:
        return _result(f, **common, note=fail_note)
    if confidence < min_conf:
        return _result(f, **common, note=f"확신 낮음 {confidence:.2f} → 빈칸 유지 · 직접 입력")

    # 3. disagreements between documents or with a related key -> fill the preferred value and flag
    note = ""
    nb = _value_norm(key, best["value"])
    other = next((c for c in cands[1:] if _value_norm(key, c["value"]) != nb), None)
    cmp_key = (entry or {}).get("compare_with", DEFAULT_COMPARE.get(key))
    if other is None and cmp_key:
        other = next((c for c in sorted(values.get(cmp_key, []), key=_priority)
                      if _value_norm(cmp_key, c["value"]) != nb), None)
    if other is not None:
        note = _conflict_note((entry or {}).get("conflict_note", DEFAULT_CONFLICT_NOTES.get(key)), other)
    check = (entry or {}).get("check", DEFAULT_CHECKS.get(key))
    if not note and check in CHECKS:
        note = CHECKS[check](key, best["value"], values)
    return _result(f, **common, value=form_value, action="flag" if note else "fill", note=note)


def count_results(results: list[dict[str, Any]]) -> dict[str, int]:
    return {
        "filled": sum(1 for r in results if r["action"] in ("fill", "flag")),
        "flag": sum(1 for r in results if r["action"] == "flag"),
        "empty": sum(1 for r in results if r["action"] == "leave_empty" and not r.get("missing_attachment")),
        "no_attachment": sum(1 for r in results if r.get("missing_attachment")),
        "total": len(results),
    }


def match(case_id: str, page: dict[str, Any]) -> dict[str, Any]:
    """Match every scanned field of `page` to the case's extracted values."""
    fmap = find_fieldmap(page)
    entries: dict[str, dict[str, Any]] = {}
    for e in (fmap or {}).get("fields", []):
        entries[e["selector"]] = e
    values: dict[str, list[dict[str, Any]]] = {}
    for v in store.list_fields(case_id):
        values.setdefault(v["key"], []).append(v)
    docs = store.list_documents(case_id)

    never = set((fmap or {}).get("never_touch") or [])
    results, skipped = [], 0
    for f in page.get("fields") or []:
        if is_protected(f) or _selector_keys(f) & never:
            skipped += 1
            continue
        entry = next((entries[s] for s in _selector_keys(f) if s in entries), None)
        results.append(match_field(f, entry, values, docs, (fmap or {}).get("defaults")))
    counts = count_results(results)
    counts["protected"] = skipped
    store.audit("autofill.match", case_id, clean_url(page.get("url") or ""), actor="extension",
                fieldmap=(fmap or {}).get("id"), **{k: v for k, v in counts.items()})
    return {
        "case_id": case_id,
        "fieldmap": {"id": fmap["id"], "title": fmap.get("title"), "screen_version": fmap.get("screen_version")}
        if fmap else None,
        "results": results,
        "counts": counts,
    }


# ---- case view for the side panel --------------------------------------------------

def case_view(case_id: str) -> dict[str, Any] | None:
    case = store.get_case(case_id)
    if not case:
        return None
    docs = store.list_documents(case_id)
    grouped: dict[str, list[dict[str, Any]]] = {}
    for v in store.list_fields(case_id):
        if v["key"] in RECORD_KEYS:  # which certificate a value came from; nothing to fill
            continue
        grouped.setdefault(v["key"], []).append(v)
    values = []
    for key, cands in grouped.items():
        best = sorted(cands, key=_priority)[0]
        view = _candidate_view(best)
        values.append({"key": key, "label": _key_label(key), **view, "count": len(cands),
                       "masked": _kind(key) == "pii" or _is_masked(best["value"])})
    order = list(FIELD_KEYS)
    values.sort(key=lambda v: order.index(v["key"]) if v["key"] in order else len(order))
    return {
        "case": {"id": case["id"], "case_no": case.get("case_no"), "title": case.get("title")},
        "documents": [{"id": d["id"], "filename": d["filename"], "doc_type": _doc_type(d).value,
                       "doc_tag": _doc_tag(d), "page_count": d.get("page_count")} for d in docs],
        "missing_docs": case["meta"].get("missing_docs", []),
        "values": values,
    }


# ---- input log -------------------------------------------------------------------

def write_log(case_id: str, page_url: str, entries: list[dict[str, Any]], fieldmap: str | None = None,
              actor: str = "reviewer") -> dict[str, Any]:
    batch = store.new_id("af_")
    t = store.now()
    url = clean_url(page_url)
    rows = []
    for e in entries:
        key = e.get("field_key")
        value = "" if _kind(key) == "pii" or _is_masked(str(e.get("value") or "")) else str(e.get("value") or "")
        ev = e.get("evidence") or {}
        rows.append((
            batch, case_id, url, fieldmap, str(e.get("selector") or "")[:300], key, str(e.get("label") or "")[:200],
            value[:500], ev.get("filename"), ev.get("doc_id"), ev.get("page"), e.get("confidence"),
            e.get("action"), e.get("status"), str(e.get("note") or "")[:300], actor, t,
        ))
    with store.connect() as c:
        c.executemany(
            "INSERT INTO autofill_log(batch_id, case_id, page_url, fieldmap, selector, field_key, label, value,"
            " evidence_doc, evidence_doc_id, evidence_page, confidence, action, status, note, actor, ts)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            rows,
        )
    statuses = [e.get("status") for e in entries]
    summary = {
        "filled": sum(1 for s in statuses if s in ("filled", "attached")),
        "flag": sum(1 for e in entries if e.get("action") == "flag" and e.get("status") == "filled"),
        "empty": sum(1 for e in entries if e.get("status") in ("blank", "kept", "rejected", "missing")),
        "no_attachment": sum(1 for s in statuses if s == "no_attachment"),
        "refused": sum(1 for s in statuses if s == "refused"),
    }
    store.audit("autofill.fill", case_id, url, actor=actor, batch=batch, fieldmap=fieldmap,
                entries=len(rows), **summary)
    return {"batch_id": batch, "saved": len(rows), "summary": summary}


def list_log(case_id: str | None = None, limit: int = 500) -> list[dict[str, Any]]:
    if case_id:
        return store.rows("SELECT * FROM autofill_log WHERE case_id=? ORDER BY id DESC LIMIT ?", (case_id, limit))
    return store.rows("SELECT * FROM autofill_log ORDER BY id DESC LIMIT ?", (limit,))


# ---- pairing (side panel <-> engine) ---------------------------------------------------

PAIR_TTL = 300.0           # a code is valid 5 minutes
PAIR_WINDOW = 60.0         # rate-limit window for /pair
PAIR_MAX_ATTEMPTS = 10     # attempts per window
PAIR_MAX_FAILURES = 5      # wrong codes before the open code is withdrawn


@dataclass
class Pairing:
    """One open 6-digit code at a time, single use, 5 minutes. In memory only."""

    clock: Callable[[], float] = time.monotonic
    code: str | None = None
    expires: float = 0.0
    attempts: list[float] = field(default_factory=list)
    failures: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def issue(self) -> dict[str, Any]:
        with self._lock:
            self.code = f"{secrets.randbelow(10**6):06d}"
            self.expires = self.clock() + PAIR_TTL
            self.failures = 0
            return {"code": self.code, "ttl": int(PAIR_TTL)}

    def exchange(self, code: str) -> str:
        """Return 'ok', 'limited', 'withdrawn' or 'bad'. A good code is used up."""
        with self._lock:
            now = self.clock()
            self.attempts = [a for a in self.attempts if now - a < PAIR_WINDOW]
            if len(self.attempts) >= PAIR_MAX_ATTEMPTS:
                return "limited"
            self.attempts.append(now)
            if self.code and now >= self.expires:
                self.code = None
            if self.code and secrets.compare_digest(str(code or ""), self.code):
                self.code = None
                self.failures = 0
                return "ok"
            self.failures += 1
            if self.failures >= PAIR_MAX_FAILURES and self.code:
                self.code = None
                return "withdrawn"
            return "bad"
