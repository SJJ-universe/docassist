"""Declarative check items of a criteria pack (`method: check`).

the user loads their own standards as a criteria pack (criteria_pack.py). An item that states a plain
fact needs no Python rule: `method: check`, `check: <kind>`, `params: {...}`:

  doc_present      {doc}                        a paper is submitted (a built-in document type, or a paper the table
                                                names in `doc_names`, found by file name or first-page title)
  text_present     {any, all, docs}             some words stand in one block of the searched documents
  number_at_least  {label, value, unit, docs}   the number next to the label (same line or table row) is at least
  number_at_most   {label, value, unit, docs}   ... at most the value
  ratio_at_least   {of, per, per_count, docs}   one «of» for every `per_count` «per» (one staff member per 50 participants)

Each check takes (ctx, item) like a rule (rules.RULES) and returns a Judgment, and goes through the guards every rule
goes through:

- the scan guard (rules.scan_guard): a value or text read from a scan never settles a verdict; a typed value that a
  scanned reading of the same label contradicts holds the item showing both;
- «not found» is tri-state: «… 없음» over a searched document holding unread content (scanned text, a page without
  text, content the engine saw but did not read, a file it could not read) is 판단 유보 (rules._unread_markers);
- a missing paper that a merged file seems to hold is 판단 유보 (judge._merged_hold through `absent`; a named paper
  by its page title, `_named_inside`).

Anything a check cannot decide is 판단 유보, never a guess: no value directly after the label, a range or an estimate
(«20~30명», «20명 내외»), several numbers after one label, ratio wording («1인당 30명») or a date where a count is
asked (`read_after`), the found words in a line that negates them («안전교육 미실시», `_negated_line`), and «없음» of
a paper the pack names while the case holds content nobody read (`missing_judgment`, `_all_unread`).
`problem(item, doc_names)` says in Korean what is wrong with an item's check and params: judge._validate_table turns
it into a CriteriaError when the table is loaded, the criteria screen refuses the change with it.
"""

from __future__ import annotations

import functools
import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from . import classify, extract, rules, store
from .models import DocType, Evidence, Judgment, Verdict

CHECKS: dict[str, Callable[..., Judgment]] = {}
SPECS: dict[str, dict[str, Any]] = {}

UNITS = ("명", "원", "시간", "일", "회", "%")
BUILTIN_TYPES = tuple(d.value for d in DocType if d is not DocType.OTHER)
METHOD_LABELS = {"model": "AI 판단", "rule": "정해진 규칙"}
TITLE_LINES = 4    # the first lines of a page looked at for a paper's title
NEAR = 24          # a number belongs to a label when it starts at most this many characters after it
MAX_WORDS = 20     # words per list param
MAX_WORD = 40      # characters per word


def check(kind: str, label: str, params: list[dict[str, Any]]):
    """Register a declarative check; every verdict goes through the scan guard (as rules.rule does)."""

    def deco(fn: Callable[..., Judgment]) -> Callable[..., Judgment]:
        @functools.wraps(fn)
        def guarded(ctx: Any, item: dict[str, Any]) -> Judgment:
            return rules.scan_guard(ctx, item, fn(ctx, item))

        CHECKS[kind] = guarded
        SPECS[kind] = {"kind": kind, "label": label, "params": params}
        return guarded

    return deco


def _param(name: str, label: str, kind: str, required: bool = True, **extra: Any) -> dict[str, Any]:
    return {"name": name, "label": label, "type": kind, "required": required, **extra}


_DOCS = _param("docs", "찾을 서류", "docs", False)


def specs() -> list[dict[str, Any]]:
    """The check kinds for the criteria screen: [{kind, label, params: [{name, label, type, required}]}]."""
    return [{**s, "params": [dict(p) for p in s["params"]]} for s in SPECS.values()]


def method_label(item: dict[str, Any]) -> str:
    """How an item is judged, in the words of the criteria screen («AI 판단», «서류 있음», «숫자 기준(이상)» …)."""
    if item.get("method") == "check":
        spec = SPECS.get(str(item.get("check") or ""))
        return spec["label"] if spec else "확인 방법 확인 필요"
    return METHOD_LABELS.get(str(item.get("method") or ""), str(item.get("method") or ""))


# ---- validation ------------------------------------------------------------------------------------------------

def josa(word: str, pair: str) -> str:
    """The Korean particle that fits after `word`: pair «은는», «이가», «을를» -> the first after a final consonant
    («기준값은»), the second after a vowel («단위는»)."""
    last = next((ch for ch in reversed(word or "") if "가" <= ch <= "힣"), "")
    if not last:
        return pair[0]
    return pair[0] if (ord(last) - 0xAC00) % 28 else pair[1]

def _words_ok(v: Any) -> bool:
    return (isinstance(v, list) and 0 < len(v) <= MAX_WORDS
            and all(isinstance(w, str) and w.strip() and len(w) <= MAX_WORD for w in v))


def _doc_ok(v: Any, doc_names: dict[str, Any]) -> bool:
    return isinstance(v, str) and (v in BUILTIN_TYPES or v in doc_names)


def _type_problem(p: dict[str, Any], v: Any, doc_names: dict[str, Any]) -> str | None:
    kind, label = p["type"], p["label"]
    topic = f"«{label}»{josa(label, '은는')}"
    if kind == "words" and not _words_ok(v):
        return f"{topic} 낱말 목록이어야 합니다(예: [안전 교육, 안전교육]). 낱말을 쉼표로 나누어 적으세요"
    if kind == "number" and (isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0 or abs(v) >= 1e15
                             or not math.isfinite(v)):
        return f"{topic} 0 이상의 숫자여야 합니다. 숫자만 적으세요(예: 100)"
    if kind == "count" and (isinstance(v, bool) or not isinstance(v, int) or v < 1):
        return f"{topic} 1 이상의 정수여야 합니다. 숫자만 적으세요(예: 50)"
    if kind == "unit" and v not in UNITS:
        return f"{topic} {'·'.join(UNITS)} 가운데 하나여야 합니다. 단위를 다시 고르세요"
    if kind == "doc" and not _doc_ok(v, doc_names):
        return f"«{label}»에 적은 서류({v})를 모릅니다. 서류 목록에서 다시 고르세요"
    if kind == "docs" and not (isinstance(v, list) and v and all(_doc_ok(x, doc_names) for x in v)):
        return f"«{label}»에 모르는 서류가 있습니다. 서류 목록에서 다시 고르세요"
    return None


def problem(item: dict[str, Any], doc_names: dict[str, Any] | None = None) -> str | None:
    """What is wrong with a `method: check` item, in Korean with the next step, or None when it can be judged."""
    names = doc_names if isinstance(doc_names, dict) else {}
    kind = item.get("check")
    choices = "·".join(s["label"] for s in SPECS.values())
    if not kind:
        return f"확인 방법(check)이 비어 있습니다. {choices} 가운데 하나를 고르세요"
    spec = SPECS.get(str(kind))
    if spec is None:
        return f"모르는 확인 방법({kind})입니다. {choices} 가운데 하나를 고르세요"
    params = item.get("params")
    if params is None:
        params = {}
    if not isinstance(params, dict):
        return "확인 조건(params)을 읽지 못했습니다. 조건을 다시 적으세요"
    known = {p["name"] for p in spec["params"]}
    extra = sorted(str(k) for k in params if k not in known)
    if extra:
        return f"{spec['label']}에 쓰지 않는 조건({', '.join(extra)})이 있습니다. 그 조건을 지우세요"
    for p in spec["params"]:
        v = params.get(p["name"])
        if v is None or v == [] or v == "":
            if p["required"]:
                return f"{spec['label']}의 «{p['label']}» 값이 없습니다. «{p['label']}» 값을 적으세요"
            continue
        err = _type_problem(p, v, names)
        if err:
            return err
    if kind == "text_present" and not (params.get("any") or params.get("all")):
        return "내용 있음의 «찾을 말» 값이 없습니다. 찾을 말을 하나 이상 적으세요"
    return None


# ---- documents ---------------------------------------------------------------------------------------------------

def _names(ctx: Any) -> dict[str, Any]:
    n = (getattr(ctx, "criteria", None) or {}).get("doc_names") or {}
    return n if isinstance(n, dict) else {}


def doc_label(key: str, doc_names: dict[str, Any] | None = None) -> str:
    """Korean name of a built-in document type or of a paper the table names."""
    if key in rules.DOC_NAME:
        return rules.DOC_NAME[key]
    entry = (doc_names or {}).get(key)
    return str(entry.get("label") or key) if isinstance(entry, dict) else str(key)


def required_names(table: dict[str, Any]) -> dict[str, Any]:
    """The papers of `doc_names` a case must hold: those the table's items in use name (their `docs`, a check's
    `doc` or `docs`) and those `required_docs` lists. A named paper no item uses any more is not asked for."""
    names = table.get("doc_names") or {}
    if not isinstance(names, dict) or not names:
        return {}
    used: set[str] = {str(r) for r in table.get("required_docs") or []}
    for it in table.get("items") or []:
        if not isinstance(it, dict) or it.get("enabled", True) is False:
            continue
        p = it.get("params") if isinstance(it.get("params"), dict) else {}
        used |= {str(d) for d in it.get("docs") or []} | {str(d) for d in p.get("docs") or []}
        if p.get("doc"):
            used.add(str(p["doc"]))
    return {k: v for k, v in names.items() if k in used}


def _doc_name(d: dict[str, Any]) -> str:
    return rules.DOC_NAME.get(d.get("doc_type") or "", "") or Path(d.get("filename") or "서류").stem


def _named(ctx: Any, key: str) -> list[tuple[dict[str, Any], str, dict[str, Any] | None]]:
    """Current documents that are the named paper `key`: [(document, «file» | «title», title block)]."""
    cache = ctx.extra.setdefault("named_docs", {})
    if key not in cache:
        entry = _names(ctx).get(key)
        entry = entry if isinstance(entry, dict) else {}
        out = []
        for d in ctx.documents:
            title, block = classify.doc_title(store.list_blocks(d["id"]))
            how = classify.name_match(entry, d.get("filename") or "", title)
            if how:
                out.append((d, how, block))
        cache[key] = out
    return cache[key]


def docs_of(ctx: Any, key: str) -> list[dict[str, Any]]:
    """The current documents of a built-in type, or that are a paper the table names (`doc_names`)."""
    if key in BUILTIN_TYPES or key == DocType.OTHER.value or not _names(ctx).get(key):
        return ctx.docs_of(key)
    return [d for d, _, _ in _named(ctx, key)]


_docs_of = docs_of


def _scope(ctx: Any, item: dict[str, Any]) -> tuple[list[str], list[dict[str, Any]]]:
    """(the document keys the check searches, their current documents). Keys: the check's `docs`, else the item's
    `docs`; none named means every document of the case."""
    keys = [str(k) for k in ((item.get("params") or {}).get("docs") or item.get("docs") or [])]
    if not keys:
        return [], list(ctx.documents)
    docs: list[dict[str, Any]] = []
    seen: set[str] = set()
    for k in keys:
        for d in _docs_of(ctx, k):
            if d["id"] not in seen:
                seen.add(d["id"])
                docs.append(d)
    return keys, docs


def missing_judgment(ctx: Any, item: dict[str, Any], keys: list[str]) -> Judgment:
    """보완 필요 «<서류> 없음 · 제출 필요»: none of the papers an item searches was submitted (an absence finding:
    judge._merged_hold holds it when a merged file seems to hold one). For the built-in types exactly rules._missing;
    a paper the pack names is called by its label."""
    held = inside_hold(ctx, item, keys, named_only=True)
    if held is not None:
        return held
    names = "·".join(doc_label(k, _names(ctx)) for k in keys)
    named = any(_is_named(ctx, k) for k in keys)
    # a named paper is known only by a file name or a title read from text: «없음» over unread content is held
    j = rules._j(item, Verdict.SUPPLEMENT, f"{names} 없음 · 제출 필요",  # noqa: SLF001
                 decided_by=_all_unread(ctx) if named else None)
    j.absent = list(keys)
    return j


def _is_named(ctx: Any, key: str) -> bool:
    return key not in BUILTIN_TYPES and isinstance(_names(ctx).get(key), dict)


def _all_unread(ctx: Any) -> list[Evidence]:
    """Markers for everything unread in the case's current documents (rules._unread_markers: a file the engine could
    not read, a page without text, text read from a scan, content seen but not read). A paper the pack names is
    found by a file name or a page title, so its «없음» cannot rely on a case that holds any of these."""
    if "all_unread" not in ctx.extra:
        marks = []
        for d in ctx.documents:
            for m in rules._unread_markers(d):  # noqa: SLF001
                m._doc_name = _doc_name(d)  # type: ignore[attr-defined]  # a file of no built-in type by its name
                marks.append(m)
        ctx.extra["all_unread"] = marks
    return list(ctx.extra["all_unread"])


def named_state(ctx: Any, key: str) -> dict[str, Any] | None:
    """Why a paper the pack names may be there although no file is it: {in_file, page} when a later page of a
    submitted file is titled so, {unread: True} when the case holds content nobody read; None when its absence is
    plain. The case's missing-paper list (pipeline.refresh_case) says «확인 필요» with it instead of «미제출»."""
    inside = _named_inside(ctx, key)
    if inside is not None:
        return {"in_file": inside[0].get("filename") or "", "page": inside[1]}
    return {"unread": True} if _all_unread(ctx) else None


def inside_hold(ctx: Any, item: dict[str, Any], keys: list[str], named_only: bool = False) -> Judgment | None:
    """판단 유보 (guard «merged») when a merged file seems to hold one of the absent papers `keys`: a built-in type by
    the file's parts (classify.merged_parts), a paper the pack names by a page title (`_named_inside`). With
    `named_only` the hold is made only when a named paper is found so (judge._merged_hold covers the built-in types
    of an absence finding). None when no merged file holds any of them."""
    names = _names(ctx)
    merged = getattr(ctx, "merged", None) or {}
    parts: list[str] = []
    evidence: list[Evidence] = []
    found = found_named = False
    for k in keys:
        label = doc_label(k, names)
        if _is_named(ctx, k):
            inside = _named_inside(ctx, k)
            if inside is not None:
                d, page, b = inside
                parts.append(f"{label} 없음 · 합본 파일 {d['filename']} {page}쪽에 있을 수 있음")
                evidence.append(rules._block_ev(d, b))  # noqa: SLF001
                found = found_named = True
                continue
        elif k in merged:
            m = merged[k]
            parts.append(f"{label} 없음 · 합본 파일 {m['filename']} {m['page']}쪽에 있을 수 있음")
            ev = rules.merged_evidence(ctx, m)
            if ev is not None:
                evidence.append(ev)
            found = True
            continue
        parts.append(f"{label} 없음")
    if not found or (named_only and not found_named):
        return None
    j = rules._j(item, Verdict.DEFER, " · ".join(parts) + " · 원문 확인", evidence)  # noqa: SLF001
    j.guard = "merged"
    j.absent = list(keys)
    return j


_missing = missing_judgment


def _unread(docs: list[dict[str, Any]]) -> list[Evidence]:
    """Markers for the content of the searched documents a «not found» cannot rely on (rules._unread_markers)."""
    return [m for d in docs for m in rules._unread_markers(d)]  # noqa: SLF001


def _blocks(docs: list[dict[str, Any]]) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    out = [(d, b) for d in docs for b in store.list_blocks(d["id"])]
    out.sort(key=lambda db: db[1].get("styled") in (0, False))  # typed blocks first, order kept otherwise
    return out


def _first_ev(d: dict[str, Any]) -> Evidence:
    b = next((x for x in store.list_blocks(d["id"]) if (x.get("text") or "").strip() and x.get("kind") != "image"),
             None)
    if b is None:
        return Evidence(doc_id=d["id"], filename=d.get("filename") or "", page=1, snippet="",
                        doc_type=d.get("doc_type"))
    return rules._block_ev(d, b)  # noqa: SLF001


def _flat(s: str | None) -> str:
    return re.sub(r"\s+", "", s or "").lower()


def _words(v: Any) -> list[str]:
    return [str(w).strip() for w in (v or []) if str(w).strip()]


# ---- doc_present -------------------------------------------------------------------------------------------------

def _named_inside(ctx: Any, key: str) -> tuple[dict[str, Any], int, dict[str, Any]] | None:
    """A later page of a submitted file whose title is the named paper (a merged file): (document, page, block)."""
    entry = _names(ctx).get(key)
    words = [_flat(w) for w in classify.name_keywords(entry if isinstance(entry, dict) else {})]
    for d in ctx.documents:
        pages: dict[int, list[tuple[str, dict[str, Any]]]] = {}
        for b in store.list_blocks(d["id"]):
            if b.get("kind") == "image" or not (b.get("text") or "").strip():
                continue
            # the page's heading may stand under a running header (the institution's name): its first short lines
            lines = pages.setdefault(int(b.get("page") or 1), [])
            if len(lines) < TITLE_LINES:
                lines += [(ln.strip(), b) for ln in (b.get("text") or "").split("\n") if ln.strip()]
        for page, lines in sorted(pages.items())[1:]:
            for line, b in lines[:TITLE_LINES]:
                if len(line) <= 40 and any(w and w in _flat(line) for w in words):
                    return d, page, b
    return None


@check("doc_present", "서류 있음", [_param("doc", "서류", "doc")])
def doc_present(ctx: Any, item: dict[str, Any]) -> Judgment:
    key = str((item.get("params") or {}).get("doc") or "")
    label = doc_label(key, _names(ctx))
    if key in BUILTIN_TYPES:
        docs = ctx.docs_of(key)
        if not docs:
            return _missing(ctx, item, [key])
        ev = _first_ev(docs[0])
        # the paper is there: a document-level fact (its type), not a value read from its text
        return rules._j(item, Verdict.MET, f"{label} 제출됨 · {docs[0]['filename']}", [ev], decided_by=[])  # noqa: SLF001
    hits = _named(ctx, key)
    if hits:
        d, how, block = next((h for h in hits if h[1] == "file"), hits[0])
        if how == "file" or block is None:
            return rules._j(item, Verdict.MET, f"{label} 제출됨 · {d['filename']}", [_first_ev(d)],  # noqa: SLF001
                            decided_by=[])
        ev = rules._block_ev(d, block)  # noqa: SLF001  # found by its title: the title's OCR mark decides
        return rules._j(item, Verdict.MET, f"{label} 제출됨 · {d['filename']} 1쪽 제목", [ev])  # noqa: SLF001
    return _missing(ctx, item, [key])  # the merged-file hold and the unread-content hold of every «없음»


# ---- text_present ------------------------------------------------------------------------------------------------

@check("text_present", "내용 있음", [_param("any", "찾을 말(하나라도)", "words", False),
                                     _param("all", "찾을 말(모두)", "words", False), _DOCS])
def text_present(ctx: Any, item: dict[str, Any]) -> Judgment:
    p = item.get("params") or {}
    any_w, all_w = _words(p.get("any")), _words(p.get("all"))
    keys, docs = _scope(ctx, item)
    if keys and not docs:
        return _missing(ctx, item, keys)
    clean = negated = scan = None  # (document, block, evidence, words, the negated line)
    for d, b in _blocks(docs):
        flat = _flat(b.get("text"))
        if not flat:
            continue
        hit = [w for w in any_w if _flat(w) in flat]
        if (any_w and not hit) or not all(_flat(w) in flat for w in all_w):
            continue
        words = hit[:1] + all_w
        evs = [rules._block_ev(d, b, w) for w in words]  # noqa: SLF001  # each word's own characters decide OCR
        found = (d, b, evs, words, _negated_line(b.get("text") or "", words))
        if any(e.ocr for e in evs):
            scan = scan or found
        elif found[4]:
            negated = negated or found
        else:
            clean = found
            break
    best = clean or negated or scan
    if best is None:
        gone = [k for k in keys if not _docs_of(ctx, k)]
        held = inside_hold(ctx, item, gone) if gone else None
        if held is not None:  # a searched paper is missing and a merged file seems to hold it
            return held
        tail = f" · {'·'.join(doc_label(k, _names(ctx)) for k in gone)} 없음" if gone else ""
        return rules._j(item, Verdict.SUPPLEMENT, f"{item['title']} 내용 없음{tail}",  # noqa: SLF001
                        decided_by=_unread(docs))
    d, b, evs, words, _line = best
    shown = ", ".join(f"«{w}»" for w in words[:3])
    if best is negated:  # the words stand in a line that may say the opposite («미실시», «□ 예 ■ 아니오»)
        return rules._j(item, Verdict.DEFER,  # noqa: SLF001
                        f"{_doc_name(d)} {b.get('page') or 1}쪽 {shown} 줄에 부정·선택 표현이 있음 · 원문 확인", evs[:1])
    return rules._j(item, Verdict.MET, f"{_doc_name(d)} {b.get('page') or 1}쪽에 {shown} 있음", evs[:1],  # noqa: SLF001
                    decided_by=evs)


_NEGATED = re.compile(r"미\s*(?:실시|가입|수립|제출|배치|이수|해당|비치|작성|확보|포함|운영|편성)|없음|없다|없습니다|없으며|없고"
                      r"|해당\s*(?:사항\s*)?없|않|아니|안\s*함|못\s*함|불가|제외|생략|예정\s*없")


def _negated_line(text: str, words: list[str]) -> str:
    """The line holding the found words when it also holds a negation or a choice that may be «no» (else «»). Words
    that span several lines are looked at over the whole block."""
    lines = [ln for ln in text.split("\n") if any(_flat(w) in _flat(ln) for w in words)] or [text]
    return next((ln.strip() for ln in lines if _NEGATED.search(ln)), "")


# ---- numbers -----------------------------------------------------------------------------------------------------

_NUM = r"\d[\d,]*(?:\.\d+)?"
_UNIT_WORD = {"명": r"(?:명|인)", "일": r"일", "%": r"(?:%|％|퍼센트)", "시간": r"시간", "회": r"회"}
_UNIT_RE = {u: re.compile(rf"({_NUM})\s*{w}") for u, w in _UNIT_WORD.items()}
# what may stand between a label and its value: punctuation, a particle, «수», «총», «계»
_GLUE = re.compile(r"(?:[\s:：=|,·\-–]|은|는|이|가|을|를|의|도|수|총|계|합계|전체|모두)*")
_PAREN = re.compile(r"[(（\[]([^)）\]\n|]{0,30})[)）\]]")
_RANGE = r"\s*(?:~|∼|〜|–|—|-|내지)\s*\d"
# a value written as a limit or an estimate is no single value («20명 내외», «30명 이상»)
_LOOSE = re.compile(r"\s*(?:내외|안팎|정도|가량|쯤|이상|이하|미만|초과|이내)")
_PARTICLE_TAIL = re.compile(r"(?:으로|로서|로|이며|이고|이다|이나|입니다|임|을|를|은|는|이|가|의|과|와|에|도|씩|까지|만)"
                            r"(?![가-힣])")
_HANGUL = re.compile(r"[가-힣]")
_OWN_LABEL_SKIP = {"총", "합계", "전체", "모두", "포함", "이상", "이하"}

# ---- money, read by position («2천5백만 원» = 25,000,000) --------------------------------------------------------
_MONEY_TOKEN = re.compile(r"(?:\d[\d,]*(?:\.\d+)?\s*(?:억|만|천|백|십)\s*(?:(?:만|억)\s*)?)+(?:\d[\d,]*\s*원|원)?"
                          r"|\d[\d,]*\s*원")
_MONEY_PART = re.compile(r"(\d+(?:\.\d+)?)?(억|만|천|백|십)|(\d+(?:\.\d+)?)")
_SMALL = {"천": 1000, "백": 100, "십": 10}
_BIG = {"억": 10**8, "만": 10**4}
_SCALE = re.compile(r"(?:단위\s*[:：]?\s*|[(（\[]\s*)(억|천만|백만|십만|만|천|백)?\s*원\s*(?:[)）\]]|$|[\s,|])")
_SCALE_OF = {"억": 10**8, "천만": 10**7, "백만": 10**6, "십만": 10**5, "만": 10**4, "천": 10**3, "백": 100, None: 1}


def _money_value(raw: str) -> int | None:
    """«1억 2천 5백만 원» -> 125000000: 천·백·십 multiply the digit inside the current 만/억 group, which 만 or 억
    closes. None when the text is not such a number."""
    s = re.sub(r"[\s,원]", "", raw)
    total, group, pos = 0.0, 0.0, 0
    for m in _MONEY_PART.finditer(s):
        if m.start() != pos:
            return None
        pos = m.end()
        num, unit, bare = m.group(1), m.group(2), m.group(3)
        if bare is not None:
            group += float(bare)
        elif unit in _SMALL:
            group += (float(num) if num else 1.0) * _SMALL[unit]
        else:
            group += float(num) if num else 0.0
            total += (group or 1.0) * _BIG[unit]
            group = 0.0
    if pos != len(s):
        return None
    total += group
    return int(round(total)) if total > 0 else None


def _money_match(m: re.Match, text: str) -> tuple[int, str] | None:
    """A money token is taken only when it ends in 원 or no Hangul letter follows its unit («14 만료», «1천명» are
    no money) and it is not the tail of another number or a date («2026.10.14 만 …»)."""
    raw = m.group(0).strip()
    if m.start() and text[m.start() - 1] in "0123456789.,":
        return None
    if not raw.endswith("원") and _HANGUL.match(text[m.end():m.end() + 1] or ""):
        return None
    if text[m.end():m.end() + 1] == "당":
        return None
    v = _money_value(raw)
    return (v, raw) if v is not None else None


def find_money(text: str) -> tuple[int, str, int, int] | None:
    """The first amount of money in `text`: (원, the text read, start, end)."""
    for m in _MONEY_TOKEN.finditer(text or ""):
        got = _money_match(m, text)
        if got:
            return got[0], got[1], m.start(), m.end()
    return None


def scale_of(hint: str) -> int | None:
    """The unit a table states for its bare numbers («(만원)», «단위: 천원»): the multiplier, 1 when none is
    stated, None when two different ones are."""
    found = {_SCALE_OF.get(m.group(1), 1) for m in _SCALE.finditer(hint or "")}
    if len(found) > 1:
        return None
    return found.pop() if found else 1


def _number(s: str) -> float | None:
    try:
        return float(s.replace(",", ""))
    except ValueError:
        return None


@dataclass
class Doubt:
    """Text after a label that holds no single value: a range, an estimate, several different numbers."""

    raw: str


def _tokens(text: str, unit: str) -> list[tuple[float, int, int]]:
    """Every number with `unit` in `text`: (value, start, end)."""
    if unit == "원":
        out = []
        for m in _MONEY_TOKEN.finditer(text):
            got = _money_match(m, text)
            if got:
                out.append((float(got[0]), m.start(), m.end()))
        return out
    return [(v, m.start(), m.end()) for m in _UNIT_RE[unit].finditer(text) for v in [_number(m.group(1))]
            if v is not None]


def _own_label(between: str) -> bool:
    """Whether a later number has its own label before it («…, 운영요원 4명»): it is then another fact, not a second
    value of the label being read."""
    words = re.findall(r"[가-힣A-Za-z]+", between)
    if words and _HANGUL.match(between[:1] or ""):
        words = words[1:]  # the particle attached to the number before it («60명으로»)
    return any(len(w) >= 2 and w not in _OWN_LABEL_SKIP for w in words)


def read_after(text: str, unit: str, scale: int | None = 1) -> tuple[float, str] | Doubt | None:
    """The value that directly follows a label: (value, the text read), a Doubt when the text holds no single value
    (a range «20~30명», an estimate or limit «20명 내외», a smaller unit after it «2시간 30분», a second different
    number without a label of its own, a bare number under two different stated units), or None when no value of
    `unit` directly follows (other words stand between, «1인당», «50명당», «3일차», a date «10월 14일»). Only
    punctuation, a particle or a bracket without a number of that unit may stand between the label and the value;
    the value may carry a particle («60명으로», «2회를»). A lone number (a cell or line holding only it) is taken
    without its unit, multiplied by `scale` for money («(만원)» in the header)."""
    head = text or ""
    pos = _GLUE.match(head).end()
    while True:
        par = _PAREN.match(head, pos)
        if par is None:
            break
        if _tokens(par.group(1), unit):
            return None  # «(운영요원 4명 포함) 64명»: which number belongs to the label is not decidable here
        pos = _GLUE.match(head, par.end()).end()
    if unit == "일":
        stay_prefix = re.match(r"\d+\s*박\s*", head[pos:])
        if stay_prefix:
            pos += stay_prefix.end()
    if pos > NEAR:
        return None
    rest = head[pos:]
    if not re.match(r"\d", rest):
        return None
    shown = rest.split("\n")[0].strip()[:40]
    word = "" if unit == "원" else _UNIT_WORD[unit]
    if re.match(rf"{_NUM}\s*(?:{word}|원|[억만천백십]+\s*원?)?{_RANGE}", rest):
        return Doubt(shown)
    value: float | None = None
    raw = ""
    end = 0
    if unit == "원":
        m = _MONEY_TOKEN.match(rest)
        got = _money_match(m, rest) if m else None
        if got:
            value, raw, end = float(got[0]), got[1], m.end()
    else:
        m = _UNIT_RE[unit].match(rest)
        if m:
            tail = rest[m.end():]
            if tail[:1] == "당" or (unit in ("일", "회") and re.match(r"\s*[차자]", tail)) \
                    or (unit == "%" and tail[:1] in ("p", "P", "포")):
                return None
            if unit in ("명", "회") and _HANGUL.match(tail[:1] or "") and not _PARTICLE_TAIL.match(tail) \
                    and not _LOOSE.match(tail):
                return None  # «4인용», «1회용»: another word, not a count
            if unit == "시간" and re.match(r"\s*\d+\s*분", tail):
                return Doubt(shown)
            value, raw, end = _number(m.group(1)), m.group(0).strip(), m.end()
    if value is None:
        b = re.match(rf"({_NUM})\s*(?:$|[|\n(])", rest)
        if b is None:
            return None
        if unit == "원" and scale is None:
            return Doubt(shown)
        value, raw, end = _number(b.group(1)), b.group(1), b.end(1)
        if value is not None and unit == "원":
            value *= scale or 1
        if value is None:
            return None
    elif _LOOSE.match(rest[end:]):
        return Doubt(shown)
    line = rest.split("\n")[0]
    prev = min(end, len(line))
    for v, a, z in _tokens(line, unit):
        if a < prev:
            continue
        if v != value and not _own_label(line[prev:a]):
            return Doubt(shown)
        prev = z
    return value, raw


def value_after(text: str, unit: str) -> tuple[float, str] | None:
    """read_after without the doubt: (value, the text read) or None."""
    got = read_after(text, unit)
    return got if isinstance(got, tuple) else None


def _label_re(word: str) -> re.Pattern:
    return re.compile(r"\s*".join(re.escape(c) for c in re.sub(r"\s+", "", word)))


@dataclass
class Reading:
    value: float
    raw: str
    ev: Evidence
    label: str
    doubt: bool = False


def _reading(d: dict[str, Any], b: dict[str, Any], label: str, got: tuple[float, str] | Doubt, line: str) -> Reading:
    doubt = isinstance(got, Doubt)
    value, raw = (0.0, got.raw) if doubt else got  # type: ignore[union-attr,misc]
    ev = rules._block_ev(d, b, raw)  # noqa: SLF001
    # the number or the label read by OCR: the pairing itself rests on a scan
    ev.ocr = bool(ev.ocr or extract.text_ocr(b, label))
    if line and line in (b.get("text") or ""):
        ev.snippet = line[:120]
    return Reading(value=value, raw=raw, ev=ev, label=label, doubt=doubt)


def read_values(docs: list[dict[str, Any]], labels: list[str], unit: str) -> list[Reading]:
    """Every number with `unit` next to one of the labels: after the label on the same line of a text block, or in
    the label's table cell after it and the cells to its right in the same row (read as one line). One reading per
    line or row; a line or row that holds no single value gives a reading marked `doubt` (settle holds the item)."""
    pats = [(w, _label_re(w)) for w in labels if re.sub(r"\s+", "", w)]
    out: list[Reading] = []
    for d, b in _blocks(docs):
        rows = b.get("table") if b.get("kind") == "table" and isinstance(b.get("table"), list) else None
        # the unit a table or a «단위: 천원» line states for bare numbers
        block_scale = scale_of(" ".join(m.group(0) for m in re.finditer(r"단위\s*[:：]?\s*\S{0,4}원", b.get("text") or "")))
        if rows:
            head = " | ".join(str(c or "") for c in rows[0]) if rows else ""
            for row in rows:
                cells = [str(c or "") for c in row]
                got = None
                for ci, cell in enumerate(cells):
                    for w, pat in pats:
                        m = pat.search(cell)
                        if m is None:
                            continue
                        scale = scale_of(f"{cell} | {head}")
                        if scale == 1:
                            scale = block_scale
                        got = read_after(" | ".join([cell[m.end():], *cells[ci + 1:]]), unit, scale)
                        if got:
                            out.append(_reading(d, b, w, got, " | ".join(cells)))
                            break
                    if got:
                        break
            continue
        for line in (b.get("text") or "").split("\n"):
            for w, pat in pats:
                m = pat.search(line)
                if m is None:
                    continue
                scale = scale_of(line)
                got = read_after(line[m.end():], unit, block_scale if scale == 1 else scale)
                if got:
                    out.append(_reading(d, b, w, got, line))
                    break
    return out


def fmt(v: float, unit: str) -> str:
    if unit == "원":
        return rules._money(int(v))  # noqa: SLF001
    n: float | int = int(v) if float(v).is_integer() else v
    return f"{n:,}{unit}" if isinstance(n, int) else f"{n}{unit}"


def _held(item: dict[str, Any], reason: str, evs: list[Evidence], guard: str | None = None) -> Judgment:
    j = rules._j(item, Verdict.DEFER, reason, evs)  # noqa: SLF001
    j.guard = guard
    return j


def settle(item: dict[str, Any], what: str, readings: list[Reading],
           unit: str) -> tuple[tuple[float, list[Evidence]] | None, Judgment | None]:
    """((value, deciding evidence), None) when the readings give one value, else (None, 판단 유보). Typed readings
    decide; a scanned reading that differs from them holds the item showing both (the scan guard's rule for values);
    only scanned readings decide too, and the scan guard then holds the verdict («스캔 인식 …»)."""
    typed = [r for r in readings if not r.ev.ocr]
    scanned = [r for r in readings if r.ev.ocr]
    pool = typed or scanned
    doubts = [r for r in pool if r.doubt]
    if doubts:  # a range, an estimate, several numbers after the label: no single value to compare
        return None, _held(item, f"{what} 값을 하나로 정하지 못함 · {doubts[0].raw} · 원문 확인", [r.ev for r in doubts][:4],
                           "scan" if not typed else None)
    values = sorted({r.value for r in pool})
    if len(values) > 1:
        shown = " · ".join(fmt(v, unit) for v in values[:3])
        return None, _held(item, f"{what} 값이 서로 다름 · {shown} · 원문 확인", [r.ev for r in pool][:4],
                           "scan" if not typed else None)
    v = values[0]
    if typed:
        other = next((r for r in scanned if r.value != v), None)
        if other is not None:
            return None, _held(item, f"{what} 입력 값과 스캔 인식 값이 서로 다름 · 입력 {fmt(v, unit)} · 스캔 인식 "
                                     f"{fmt(other.value, unit)} · 원본과 대조해 판단하세요",
                               [typed[0].ev, other.ev], "scan")
    return (v, [r.ev for r in pool if r.value == v]), None


def _numbers(ctx: Any, item: dict[str, Any], most: bool) -> Judgment:
    p = item.get("params") or {}
    labels, limit, unit = _words(p.get("label")), float(p.get("value") or 0), str(p.get("unit") or "")
    keys, docs = _scope(ctx, item)
    if keys and not docs:
        return _missing(ctx, item, keys)
    what = labels[0] if labels else item["title"]
    readings = read_values(docs, labels, unit)
    if not readings:
        return rules._j(item, Verdict.DEFER, f"{what} 값을 찾지 못함 · 원문 확인")  # noqa: SLF001
    got, held = settle(item, what, readings, unit)
    if held is not None:
        return held
    v, evs = got  # type: ignore[misc]
    ok = v <= limit if most else v >= limit
    side = ("이하" if ok else "초과") if most else ("이상" if ok else "미달")
    return rules._j(item, Verdict.MET if ok else Verdict.SUPPLEMENT,  # noqa: SLF001
                    f"{what} {fmt(v, unit)} · 기준 {fmt(limit, unit)} {side}", evs[:2], decided_by=evs)


_NUMBER_PARAMS = [_param("label", "찾을 말", "words"), _param("value", "기준값", "number"),
                  _param("unit", "단위", "unit", choices=list(UNITS)), _DOCS]


@check("number_at_least", "숫자 기준(이상)", _NUMBER_PARAMS)
def number_at_least(ctx: Any, item: dict[str, Any]) -> Judgment:
    return _numbers(ctx, item, most=False)


@check("number_at_most", "숫자 기준(이하)", [dict(x) for x in _NUMBER_PARAMS])
def number_at_most(ctx: Any, item: dict[str, Any]) -> Judgment:
    return _numbers(ctx, item, most=True)


@check("ratio_at_least", "비율 기준", [_param("of", "셀 사람(예: 운영요원)", "words"),
                                    _param("per", "기준 인원(예: 참가 인원)", "words"),
                                    _param("per_count", "몇 명당 1명", "count"), _DOCS])
def ratio_at_least(ctx: Any, item: dict[str, Any]) -> Judgment:
    p = item.get("params") or {}
    of_l, per_l, n = _words(p.get("of")), _words(p.get("per")), int(p.get("per_count") or 1)
    keys, docs = _scope(ctx, item)
    if keys and not docs:
        return _missing(ctx, item, keys)
    of_w, per_w = (of_l or ["인원"])[0], (per_l or ["인원"])[0]
    settled: list[tuple[float, list[Evidence]]] = []
    for name, labels in ((per_w, per_l), (of_w, of_l)):
        readings = read_values(docs, labels, "명")
        if not readings:
            return rules._j(item, Verdict.DEFER, f"{name} 값을 찾지 못함 · 원문 확인",  # noqa: SLF001
                            [e for _, evs in settled for e in evs[:1]])
        got, held = settle(item, name, readings, "명")
        if held is not None:
            return held
        settled.append(got)  # type: ignore[arg-type]
    (pv, pevs), (ov, oevs) = settled
    need = max(1, math.ceil(pv / n))
    evs = [*pevs[:1], *oevs[:1]]
    if ov >= need:
        return rules._j(item, Verdict.MET,  # noqa: SLF001
                        f"{per_w} {fmt(pv, '명')} · {of_w} {fmt(ov, '명')}(기준 {need}명 이상)", evs,
                        decided_by=[*pevs, *oevs])
    return rules._j(item, Verdict.MISMATCH,  # noqa: SLF001
                    f"{per_w} {fmt(pv, '명')} · {of_w} {fmt(ov, '명')} · 기준 {need}명 이상 필요", evs,
                    decided_by=[*pevs, *oevs])
