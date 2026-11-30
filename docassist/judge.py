"""Criteria judging orchestrator.

Loads the criteria table, builds a CaseContext, and dispatches each check item:
  method: rule  -> docassist.rules.RULES[item["rule"]](ctx, item)
  method: model -> docassist.model_judge.evaluate(ctx, item)
Any failure in a single item becomes 판단 유보 with a reason; one bad item never stops a run.

Background mode (docassist.model_queue): a run decides rule items and the short cuts (applies_if, missing
documents) at once, and a model item that would ask the model gets a placeholder row (verdict defer,
`pending: true`). The queue's worker later evaluates it (`decide_pending`) and writes the result into the
same row (`finish_pending`).

Scope guard: the event type the documents state (field `event_type`, typed text only; a box list counts
its ticked labels, extract.ticked_types; a negated type never matches) is compared with each `type_specific`
item's `applies_to` (else the table's). An item whose types the case does not state is 판단 유보 with the scope
reason (guard «scope») instead of being judged, and the case carries a banner (`case.meta.scope`). Several
ticked types, unreadable marks, or a scanned type that contradicts the typed one make the type unknown: every
type-specific item is held.

Code guards after a rule or model verdict: a precondition that says «does not apply» while a document it
searched is missing, holds a page without text, holds OCR text or could not be read at all is 판단 유보
(rules.absence_doubt); a finding that a document is missing while a merged file seems to hold it is 판단 유보
(guard «merged»); a model «보완 필요» over a document of the item's types that could not be read at all is 판단 유보
naming the file (`_unread_doc_hold`). Such files are also named by the confirm gate (`unreadable_documents`).

Run records and freshness: every run records the case's input revision (store.bump_input_rev), the program
version and the criteria table's fingerprint. `freshness` says whether the latest run still matches all three;
the opinion's confirm gate refuses an outdated run (opinion.confirm_blockers). A run is one case operation
(store.case_operation): runs of a case never overlap, and a run whose input revision changed while it judged
is not published (status «superseded»): the later revision wins, not the later save.

Reviewer overrides: a re-run keeps an override only when the machine reading behind it is unchanged (verdict,
guard, reason without the model probability, and the versioned key of what was judged: `deciding_key` for rule
items, with the document identity of OCR-read parts; model_judge.input_key for model items, the whole model
input). Otherwise it is dropped, audited with codes only, and the item carries `reask`: the gate asks the
reviewer again even when the new machine verdict is 충족. A row judged before an earlier revision (no current key) is
compared on verdict, guard and reason, its OCR evidence documents and the documents and pages of all its
evidence, so an upgrade keeps decisions on the same documents while a superseding document drops them.

What a screen showed: `seen_key` fingerprints the latest run, the input revision and every row's reading and
decision; confirm and «문구 확인함» refuse a screen drawn before a change (opinion.confirm).
"""

from __future__ import annotations

import functools
import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import yaml

from . import __version__, store
from .config import get_settings
from .extract import NEGATION as _NEGATION
from .extract import TYPE_SEVERAL, TYPE_UNCLEAR, group_families, type_families
from .models import FIELD_KEYS, RECORD_KEYS, Evidence, FieldValue, Judgment, Verdict


class CriteriaError(RuntimeError):
    """A criteria table that cannot be used. The message is Korean and says the next step."""


def criteria_path(name: str | None = None) -> Path:
    """The table the judge uses: the active criteria pack's `table.yaml` (criteria_pack.active_table_path:
    the standards the user loaded and applied on the criteria screen), else `<home>/criteria/<file>` (a reviewed
    table dropped into the data folder), else the built-in table, so revisions apply without rebuilding
    the program. An explicit `name` asks for that file and skips the pack."""
    s = get_settings()
    if name is None:
        from .criteria_pack import active_table_path

        pack = active_table_path()
        if pack is not None:
            return pack
    fname = name or s.criteria_file
    override = s.home / "criteria" / fname
    return override if override.is_file() else s.criteria_dir / fname


_NEXT = "고친 내용을 확인하거나, 자료 폴더 criteria 폴더에서 파일을 빼고 다시 판정하세요."
# a criteria pack's table: it is changed on the criteria screen, not in the data folder
PACK_NEXT = "«검토 기준» 화면에서 항목을 고치거나 기본 기준표로 되돌린 뒤 다시 판정하세요."
PACK_GONE_MSG = "적용한 기준 묶음의 확인 항목 파일을 찾지 못했습니다. «검토 기준» 화면에서 기준 묶음을 다시 적용하거나 기본 기준표로 되돌린 뒤 다시 판정하세요."


def _pack_table(path: Path) -> bool:
    """Whether `path` is a criteria pack's table (<home>/criteria_packs/<id>/table.yaml)."""
    try:
        return path.parent.parent.resolve() == (get_settings().home / "criteria_packs").resolve()
    except OSError:
        return False


def _type_list(v: Any) -> bool:
    return isinstance(v, list) and all(isinstance(x, str) and x.strip() for x in v)


_NAME_KEY = re.compile(r"^[a-z][a-z0-9_]{0,31}$")


def _validate_pack_fields(name: str, data: dict[str, Any], nxt: str) -> None:
    """The fields a criteria pack adds (all optional): `enabled` and `reviewed` are true or false, a `method:
    check` item names a known check with valid params (checks.problem), `doc_names` names papers beside the built-in
    types, and `required_docs` lists built-in types or such papers."""
    from . import checks
    from .models import DocType

    builtin = {d.value for d in DocType}
    names = data.get("doc_names")
    if names is not None:
        if not isinstance(names, dict):
            raise CriteriaError(f"기준표 {name}의 doc_names는 서류 이름 목록이어야 합니다. {nxt}")
        for key, entry in names.items():
            if not isinstance(key, str) or not _NAME_KEY.match(key) or key in builtin:
                raise CriteriaError(f"기준표 {name}의 doc_names 열쇠({key})는 영문 소문자로 시작하는 이름이어야 하고 "
                                    f"기본 서류 이름과 달라야 합니다. {nxt}")
            if not isinstance(entry, dict) or not str(entry.get("label") or "").strip() or (
                    entry.get("keywords") is not None and not _type_list(entry.get("keywords"))):
                raise CriteriaError(f"기준표 {name}의 doc_names {key}에는 label(서류 이름)과 keywords(찾을 말 목록)를 "
                                    f"적어야 합니다. {nxt}")
    known = builtin | set(names or {})
    req = data.get("required_docs")
    if req is not None and not (isinstance(req, list) and all(isinstance(r, str) and r in known for r in req)):
        raise CriteriaError(f"기준표 {name}의 required_docs에 모르는 서류가 있습니다. 기본 서류 이름이나 doc_names에 적은 "
                            f"서류만 적으세요. {nxt}")
    for it in data["items"]:
        for flag in ("enabled", "reviewed"):
            if flag in it and not isinstance(it[flag], bool):
                raise CriteriaError(f"기준표 {name}의 {it['id']} 항목 {flag}는 true 또는 false여야 합니다. {nxt}")
        if it.get("method") == "check" and it.get("enabled", True) is not False:
            why = checks.problem(it, names or {})
            if why:
                raise CriteriaError(f"기준표 {name}의 {it['id']} 항목: {why}. {nxt}")


def _validate_table(name: str, data: dict[str, Any], nxt: str = _NEXT) -> None:
    """The shape the scope guard relies on. A slip (a scalar `applies_to`, a number, a table written for an earlier revision
    without `type_specific`) must stop judging with a next step, not silently turn the guard off or on."""
    _NEXT = nxt  # noqa: N806 - the next step of this table's messages (a criteria pack is changed on its screen)
    items = data["items"]
    applies = data.get("applies_to")
    if applies is not None and not _type_list(applies):
        raise CriteriaError(f"기준표 {name}의 applies_to는 유형 목록이어야 합니다(예: [일반단체 야외형, 야외형]). {_NEXT}")
    for it in items:
        ts = it.get("type_specific")
        if ts is not None and not isinstance(ts, bool):
            raise CriteriaError(f"기준표 {name}의 {it['id']} 항목 type_specific은 true 또는 false여야 합니다. {_NEXT}")
        own = it.get("applies_to")
        if own is not None:
            if not own or not _type_list(own):
                raise CriteriaError(f"기준표 {name}의 {it['id']} 항목 applies_to는 유형 목록이어야 합니다"
                                    f"(예: [야외형]). {_NEXT}")
            if ts is not True:
                raise CriteriaError(f"기준표 {name}의 {it['id']} 항목에 applies_to가 있으면 type_specific: true도 "
                                    f"적어야 합니다. {_NEXT}")
        elif ts is True and not applies:
            raise CriteriaError(f"기준표 {name}의 {it['id']} 항목은 유형 전용(type_specific: true)인데 대상 "
                                f"유형(applies_to)이 항목에도 기준표에도 없습니다. {_NEXT}")
    if applies and not any(it.get("type_specific") for it in items):
        tail = ("유형 전용 항목에 type_specific: true를 적거나, 자료 폴더 criteria 폴더에서 파일을 빼고 다시 판정하세요."
                if nxt == _NEXT_FOLDER else nxt)
        raise CriteriaError(f"기준표 {name}에 applies_to(대상 유형)가 있지만 유형 전용 항목(type_specific: true)이 "
                            f"없습니다. {tail}")
    _validate_pack_fields(name, data, nxt)


_NEXT_FOLDER = _NEXT


def check_table(data: Any, name: str = "«기준 묶음»", nxt: str = PACK_NEXT) -> dict[str, Any]:
    """Validate a criteria table held in memory (a criteria pack before it is written or applied) exactly as a
    table file is validated when loaded. Returns the table as the judge uses it: items marked `enabled: false`
    are left out (not judged, not shown in the opinion). Raises CriteriaError (Korean next step)."""
    items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(items, list) or not all(isinstance(i, dict) and i.get("id") and i.get("method") for i in items):
        raise CriteriaError(f"{name}에 확인항목(items: id·method)이 없습니다. {nxt}")
    ids = [str(i["id"]) for i in items]
    for i in items:  # every judge path names an item by its title
        if not isinstance(i.get("title"), str) or not i["title"].strip():
            raise CriteriaError(f"{name}의 {i['id']} 항목에 확인 항목 이름(title)이 없습니다. 이름을 적으세요. {nxt}")
    if len(set(ids)) != len(ids):
        raise CriteriaError(f"{name}에 번호가 같은 확인 항목이 있습니다. 항목 번호를 서로 다르게 고치세요. {nxt}")
    _validate_table(name, data, nxt)
    used = [i for i in items if i.get("enabled", True) is not False]
    if not items:
        raise CriteriaError(f"{name}에 확인 항목이 하나도 없습니다. 기준 문서나 채운 엑셀 양식을 다시 넣으세요.")
    if not used:
        raise CriteriaError(f"{name}에 판정할 확인 항목이 없습니다(모두 «사용 안 함»). 항목을 하나 이상 사용으로 바꾸세요. {nxt}")
    if data.get("applies_to") and not any(i.get("type_specific") for i in used):
        # the same table written by hand is refused (_validate_table): the scope guard would be silently off
        raise CriteriaError(f"{name}에 대상 유형(applies_to)이 있는데 사용 중인 유형 전용 항목이 없습니다. 유형 전용 항목을 "
                            f"하나 이상 사용으로 두세요. {nxt}")
    return {**data, "items": used}


@functools.lru_cache(maxsize=8)
def _load_entry(path: str, mtime_ns: int, size: int = -1) -> tuple[dict[str, Any], str]:
    """(table, fingerprint «id|version|sha256 of the file[:16]») read once per file, modification time and size.
    A criteria pack's table is named by its title and its messages send the reviewer to the criteria
    screen; items marked `enabled: false` are left out of the table the judge uses."""
    p = Path(path)
    pack = _pack_table(p)
    nxt = PACK_NEXT if pack else _NEXT
    try:
        raw = p.read_bytes()
        data = yaml.safe_load(raw.decode("utf-8-sig"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as e:
        if pack:
            raise CriteriaError(f"적용한 기준 묶음의 확인 항목 파일을 읽지 못했습니다. {PACK_NEXT}") from e
        raise CriteriaError(
            f"기준표 {p.name}를 읽지 못했습니다. 고친 내용을 확인하거나, 자료 폴더 criteria 폴더에서 파일을 빼고 다시 판정하세요."
        ) from e
    name = f"«{data.get('title') or p.parent.name}»" if pack and isinstance(data, dict) else p.name
    items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(items, list) or not items or not all(isinstance(i, dict) and i.get("id") and i.get("method")
                                                           for i in items):
        if pack:
            raise CriteriaError(f"{name}에 확인항목(items: id·method)이 없습니다. {PACK_NEXT}")
        raise CriteriaError(
            f"기준표 {p.name}에 확인항목(items: id·method)이 없습니다. 고친 내용을 확인하거나, 자료 폴더 criteria 폴더에서 파일을 빼고 다시 판정하세요."
        )
    if pack:
        data = {**check_table(data, name, nxt), "pack_table": True}
    else:
        _validate_table(p.name, data)
        if any(i.get("enabled", True) is False for i in items):
            data = check_table(data, p.name, nxt)
    fp = f"{data.get('id') or ''}|{data.get('version') or ''}|{hashlib.sha256(raw).hexdigest()[:16]}"
    return data, fp


def _current_table(name: str | None = None) -> tuple[dict[str, Any], str]:
    path = criteria_path(name)
    try:
        st = path.stat()
    except OSError as e:
        if _pack_table(path):
            raise CriteriaError(PACK_GONE_MSG) from e
        raise CriteriaError(f"기준표 {path.name}를 찾지 못했습니다. 설치 폴더가 손상되었을 수 있으니 다시 설치하세요.") from e
    return _load_entry(str(path), st.st_mtime_ns, st.st_size)


def load_criteria(name: str | None = None) -> dict[str, Any]:
    """Cached per file and modification time, so a replaced table is picked up on the next run."""
    return _current_table(name)[0]


def criteria_fingerprint(name: str | None = None) -> str:
    """Identity of the criteria table in use: id, version and a hash of the file. A run records it."""
    return _current_table(name)[1]


load_criteria.cache_clear = _load_entry.cache_clear  # type: ignore[attr-defined]  # tests reset between homes


# Company forms that do not tell two insurers or insured parties apart («가상화재(주)» = «가상화재»).
_COMPANY_FORM = re.compile(r"주식회사|유한회사|\(\s*[주유]\s*\)|（\s*[주유]\s*）|㈜|㈲")

# Values that lose information when normalised: a count compares only a number («3» units, «120» people),
# a masked name or contact compares «김●●», a yes/no compares «true». Such a value never confirms a scan.
LOSSY_KEYS = frozenset(k for k, (_, kind, _unit) in FIELD_KEYS.items()
                       if kind in ("pii", "bool") or (kind == "int" and k != "insurance_person_limit"))


@dataclass
class CaseContext:
    case: dict[str, Any]
    documents: list[dict[str, Any]]
    fields: list[FieldValue]
    criteria: dict[str, Any]
    search_fn: Callable[[str, int], list[Evidence]] | None = None
    extra: dict[str, Any] = field(default_factory=dict)
    criteria_fp: str | None = None

    @property
    def case_id(self) -> str:
        return self.case["id"]

    def docs_of(self, doc_type: str) -> list[dict[str, Any]]:
        return [d for d in self.documents if d["doc_type"] == doc_type]

    def has_doc(self, doc_type: str) -> bool:
        return bool(self.docs_of(doc_type))

    def values(self, key: str, doc_type: str | None = None) -> list[FieldValue]:
        """All extracted values for a key (several documents may state the same fact)."""
        out = [f for f in self.fields if f.key == key and (doc_type is None or f.doc_type == doc_type)]
        return sorted(out, key=lambda f: -f.confidence)

    def value(self, key: str, doc_type: str | None = None) -> FieldValue | None:
        v = self.values(key, doc_type)
        return v[0] if v else None

    def doc_identity(self, doc_id: str | None) -> str:
        """What identifies a submitted document across runs: its file's hash (the same file submitted again is the
        same document), else its id."""
        d = next((x for x in self.documents if x.get("id") == doc_id), None)
        return str((d or {}).get("sha256") or doc_id or "")

    def record_of(self, doc_id: str | None) -> dict[str, set[str]]:
        """The values that identify the record a document states (models.RECORD_KEYS and the insurance period):
        {key: {readings}}. Insurer and insured fold only spacing and company-form notation («(주)», «㈜», «주식회사»)
        before the readings are counted: periods, slashes, parentheses, dashes and digits stay, so «제1.2문화원»
        and «제12문화원» are two readings. Policy numbers and dates are compared as extraction normalised them."""
        out: dict[str, set[str]] = {}
        for f in self.fields:
            if f.doc_id == doc_id and (f.key in RECORD_KEYS or f.key in ("insurance_start", "insurance_end")):
                v = f.value or ""
                v = re.sub(r"\s+", "", _COMPANY_FORM.sub("", v)) if f.key in ("insurer", "insured") else v.strip()
                if v:
                    out.setdefault(f.key, set()).add(v)
        return out

    def same_record(self, a: str | None, b: str | None, doc_type: str | None = None) -> bool:
        """Two documents state the same record. Insurance needs resolved values: each document has exactly
        one insurer reading and exactly one insured reading (normalised by record_of), these are equal, and the
        policy numbers match: both state exactly one and it is the same (a number is only an identity within its
        insurer). Without a number on either side, both state exactly one coverage start and end, and they are the
        same. Several distinct readings on either side, a number on one side only, or anything missing mean «not the
        same record» (a scanned reading stays held). One document is always its own record. No other document type
        has a record identity, so for them only the same document is the same record."""
        if a == b:
            return True
        if doc_type != "insurance":
            return False
        ra, rb = self.record_of(a), self.record_of(b)

        def one(r: dict[str, set[str]], k: str) -> str | None:
            v = r.get(k) or set()
            return next(iter(v)) if len(v) == 1 else None

        def same(k: str) -> bool:
            x, y = one(ra, k), one(rb, k)
            return x is not None and x == y

        if not (same("insurer") and same("insured")):
            return False
        if ra.get("insurance_policy_no") or rb.get("insurance_policy_no"):
            return same("insurance_policy_no")
        return same("insurance_start") and same("insurance_end")

    def digital_copy(self, fv: FieldValue) -> FieldValue | None:
        """Another copy of the same evidence, typed, for a value read from a scan: same key and normalised
        value, from ANOTHER document of the SAME document type that identifies the SAME record (same_record:
        e.g. the typed and the scanned copy of one certificate, the same policy number). Never the document a
        rule compares the value with, never the applicant's own claim in another document, never a lossy key
        (LOSSY_KEYS). Such a copy confirms the reading (rules.scan_guard)."""
        if fv.key in LOSSY_KEYS:
            return None
        return next((f for f in self.values(fv.key) if f is not fv and not f.ocr and f.value == fv.value
                     and f.doc_type == fv.doc_type and f.doc_id != fv.doc_id
                     and self.same_record(fv.doc_id, f.doc_id, fv.doc_type)), None)

    @property
    def merged(self) -> dict[str, dict[str, Any]]:
        """Document type -> the merged file (and page) that seems to hold it (classify.merged_parts)."""
        if "merged" not in self.extra:
            from .classify import merged_parts

            self.extra["merged"] = merged_parts(self.documents)
        return self.extra["merged"]

    def scope(self) -> dict[str, Any]:
        """Whether the case's event type is one the criteria table's items are for (see case_scope)."""
        if "scope" not in self.extra:
            self.extra["scope"] = case_scope(self.criteria, self.fields)
        return self.extra["scope"]

    def search(self, query: str, k: int = 3) -> list[Evidence]:
        if self.search_fn is None:
            return []
        return self.search_fn(query, k)

    def evidence_for(self, item: dict[str, Any], k: int = 3) -> list[Evidence]:
        """Top evidence across the item's evidence queries, de-duplicated by block."""
        seen: set[Any] = set()
        out: list[Evidence] = []
        for q in item.get("evidence", []):
            for ev in self.search(str(q), k):
                key = ev.block_id or (ev.doc_id, ev.page, ev.snippet)
                if key in seen:
                    continue
                seen.add(key)
                out.append(ev)
        out.sort(key=lambda e: -(e.score or 0))
        return out[:k]


def field_from_row(r: dict[str, Any]) -> FieldValue:
    return FieldValue(
        key=r["key"], value=r["value"], raw=r.get("raw") or r["value"], doc_id=r["doc_id"], page=r["page"] or 1,
        snippet=r.get("snippet") or "", confidence=r.get("confidence") or 0.0, method=r.get("method") or "rule",
        block_id=r.get("block_id"), doc_type=r.get("doc_type"), filename=r.get("filename"), ocr=bool(r.get("ocr")),
    )


# ---- criteria scope (applies_to vs the stated event type) --------------------------------

_WORD = re.compile(r"[가-힣A-Za-z0-9]+")
# «야외형 아님», «야외형 제외», «해당 없음», «비야외형», «비 야외형»: a negated type never matches (extract.NEGATION)

SCOPE_BANNER = "이 사례의 유형({types})은 {target} 대상이 아닙니다. 유형 전용 항목 {n}건({ids})은 판정하지 않았습니다"
SCOPE_BANNER_UNKNOWN = ("이 사례의 유형을 서류에서 찾지 못해 현재 기준표({table}) 대상인지 확인하지 못했습니다. "
                        "유형 전용 항목 {n}건({ids})은 판정하지 않았습니다")
SCOPE_BANNER_SCANNED = ("이 사례의 유형을 스캔·사진에서만 읽어({types}) 현재 기준표({table}) 대상인지 확인하지 "
                        "못했습니다. 유형 전용 항목 {n}건({ids})은 판정하지 않았습니다")
# {types} of the two UNCLEAR texts is the stored value itself («선택 표시 불명확(…)» or «여러 유형 선택(…)»), which
# already carries its own brackets: the templates must not wrap it again.
SCOPE_BANNER_UNCLEAR = ("이 사례의 유형 선택 표시를 읽지 못했습니다: {types}. 현재 기준표({table}) 대상인지 확인하지 "
                        "못해 유형 전용 항목 {n}건({ids})은 판정하지 않았습니다")
SCOPE_BANNER_CONFLICT = ("스캔·사진에서 읽은 유형({scanned})이 서류에 입력된 유형({stated})과 다릅니다. "
                         "유형 전용 항목 {n}건({ids})은 판정하지 않았습니다")
SCOPE_REASON = "유형({types})이 {target} 대상 아님 · 유형 전용 항목 판정 안 함"
SCOPE_REASON_UNKNOWN = "유형 확인 안 됨 · 기준표({table}) 유형 전용 항목 판정 안 함"
SCOPE_REASON_SCANNED = "유형 스캔 인식만 있음({types}) · 유형 전용 항목 판정 안 함 · 원문 확인"
SCOPE_REASON_UNCLEAR = "유형 확인 안 됨: {types} · 유형 전용 항목 판정 안 함 · 원문 확인"
SCOPE_REASON_CONFLICT = "스캔 인식 유형({scanned})이 입력된 유형({stated})과 다름 · 유형 전용 항목 판정 안 함 · 원문 확인"


def type_matches(stated: str, applies_to: list[str]) -> bool:
    """True when a stated event type («야외형 · 일반단체», «일반단체야외형», a box list) is one of the given
    types: every word of an `applies_to` entry occurs in a word of the stated type (word order and separators
    do not matter). A box list counts only its ticked labels (extract.ticked_types); a negated type («야외형
    아님», «비야외형», «야외형 제외»), several ticked types or unreadable marks never match."""
    from .extract import ticked_types

    text = stated or ""
    if _NEGATION.search(text) or text.startswith((TYPE_UNCLEAR, TYPE_SEVERAL)):
        return False
    read = ticked_types(text)
    if _NEGATION.search(read) or read.startswith((TYPE_UNCLEAR, TYPE_SEVERAL)):
        return False
    words = _WORD.findall(read)
    if not words:
        return False
    for entry in applies_to:
        need = _WORD.findall(str(entry))
        if need and all(any(n in w for w in words) for n in need):
            return True
    return False


def _stated_types(fields: list[FieldValue]) -> tuple[list[str], list[str]]:
    """(types stated in typed text, types read only from a scan). A value read by OCR counts as stated when
    the same value is also typed somewhere in the case."""
    from .extract import ticked_types

    vals = [f for f in fields if f.key == "event_type" and (f.value or "").strip()]
    typed_values = {f.value.strip() for f in vals if not f.ocr}
    stated: list[str] = []
    scanned: list[str] = []
    for f in vals:
        v = ticked_types(f.value.strip())  # values extracted before an earlier revision may still hold the whole box list
        if not v:
            continue
        target = stated if (not f.ocr or f.value.strip() in typed_values) else scanned
        if v not in target:
            target.append(v)
    return stated, [s for s in scanned if s not in stated]


def _named_types(label: str) -> set[str]:
    """Event types a label names, negated or not («야외형 아님» -> {야외형})."""
    from .extract import TYPE_FAMILY

    flat = re.sub(r"\s+", "", label or "")
    return {fam for word, fam in TYPE_FAMILY.items() if word in flat}


def _type_doubt(stated: list[str], scanned: list[str]) -> dict[str, str] | None:
    """Why the case's event type cannot be told although documents state one: {kind: unclear, value} for a
    typed value with several ticked types or unreadable marks; {kind: conflict, value} for a scanned value that
    contradicts the typed ones (another type or participant group, or the typed type negated)."""
    for t in stated:
        if t.startswith((TYPE_UNCLEAR, TYPE_SEVERAL)):
            return {"kind": "unclear", "value": t}
    typed_types = set().union(*(type_families(t) for t in stated)) if stated else set()
    typed_groups = set().union(*(group_families(t) for t in stated)) if stated else set()
    for s in scanned:
        if s.startswith((TYPE_UNCLEAR, TYPE_SEVERAL)):
            continue
        st, sg = type_families(s), group_families(s)
        if (_NEGATION.search(s) and _named_types(s) & typed_types) or (st and typed_types and not st & typed_types) \
                or (sg and typed_groups and not sg & typed_groups):
            return {"kind": "conflict", "value": s}
    return None


def case_scope(criteria: dict[str, Any], fields: list[FieldValue]) -> dict[str, Any]:
    """{status: match | mismatch | unknown, table, types, stated, scanned, doubt, items, held, per_item, message}.

    `stated`: the distinct event types typed in the documents; `scanned`: types read only from a scan;
    `doubt`: why a stated type cannot be used (_type_doubt: several ticked types, unreadable marks, or a scanned
    type contradicting the typed one), which makes every type-specific item unknown; `items`: the table's
    type-specific item ids; `held`: the ones this case's types do not cover (judged as 판단 유보); `per_item`:
    {item id: {status, applies_to, types}}; `types`: the stated types that some held item does not cover (or all
    stated ones); `message`: the banner (empty when nothing is held). An item without its own `applies_to` uses
    the table's; a table without `applies_to` is for every event type."""
    applies = [str(a) for a in criteria.get("applies_to") or [] if str(a).strip()]
    table = applies[0] if applies else str(criteria.get("title") or "")
    specific = [it for it in criteria.get("items") or [] if it.get("type_specific")]
    stated, scanned = _stated_types(fields)
    doubt = _type_doubt(stated, scanned)
    per_item: dict[str, dict[str, Any]] = {}
    held: list[str] = []
    off_types: list[str] = []
    for it in specific:
        entries = [str(a) for a in (it.get("applies_to") or applies)]
        if not entries:
            st, off = "match", []
        elif not stated or doubt:
            st, off = "unknown", []
        else:
            off = [t for t in stated if not type_matches(t, entries)]
            st = "mismatch" if off else "match"
        per_item[str(it["id"])] = {"status": st, "applies_to": entries, "types": off}
        if st != "match":
            held.append(str(it["id"]))
            off_types += [t for t in off if t not in off_types]
    status = "match" if not held else ("unknown" if (not stated or doubt) else "mismatch")
    ids = ", ".join(held)
    message = ""
    if status == "unknown":
        if doubt and doubt["kind"] == "unclear":
            message = SCOPE_BANNER_UNCLEAR.format(types=doubt["value"], table=table, n=len(held), ids=ids)
        elif doubt:
            message = SCOPE_BANNER_CONFLICT.format(scanned=doubt["value"], stated=" / ".join(stated), n=len(held),
                                                   ids=ids)
        elif scanned:
            message = SCOPE_BANNER_SCANNED.format(types=" / ".join(scanned), table=table, n=len(held), ids=ids)
        else:
            message = SCOPE_BANNER_UNKNOWN.format(table=table, n=len(held), ids=ids)
    elif status == "mismatch":
        if len(held) == len(specific):
            target = f"현재 기준표({table})"
        else:
            firsts = list(dict.fromkeys(per_item[i]["applies_to"][0] for i in held))
            target = f"{'·'.join(firsts)} 전용 항목"
        message = SCOPE_BANNER.format(types=" / ".join(off_types or stated), target=target, n=len(held), ids=ids)
    return {"status": status, "table": table, "types": off_types or stated, "stated": stated, "scanned": scanned,
            "doubt": doubt, "items": [str(it["id"]) for it in specific], "held": held, "per_item": per_item,
            "message": message}


def item_scope_status(item: dict[str, Any], scope: dict[str, Any]) -> str:
    pi = (scope.get("per_item") or {}).get(str(item["id"]))
    return pi["status"] if pi else scope.get("status", "match")


def scope_judgment(item: dict[str, Any], scope: dict[str, Any]) -> Judgment:
    """판단 유보 for a type-specific item the case's event type does not cover (not judged)."""
    pi = (scope.get("per_item") or {}).get(str(item["id"])) or {}
    entries = pi.get("applies_to") or [scope.get("table") or ""]
    doubt = scope.get("doubt")
    if pi.get("status", scope.get("status")) == "unknown":
        if doubt and doubt.get("kind") == "unclear":
            reason = SCOPE_REASON_UNCLEAR.format(types=doubt.get("value", ""))
        elif doubt:
            reason = SCOPE_REASON_CONFLICT.format(scanned=doubt.get("value", ""),
                                                  stated=" / ".join(scope.get("stated") or []))
        elif scope.get("scanned"):
            reason = SCOPE_REASON_SCANNED.format(types=" / ".join(scope["scanned"]))
        else:
            reason = SCOPE_REASON_UNKNOWN.format(table=entries[0])
    else:
        types = pi.get("types") or scope.get("types") or []
        reason = SCOPE_REASON.format(types=" / ".join(types), target=entries[0])
    return Judgment(item_id=item["id"], title=item["title"], verdict=Verdict.DEFER, method="rule", reason=reason,
                    area=item.get("area", ""), basis=item.get("basis", ""), guard="scope")


def build_context(case_id: str) -> CaseContext:
    from . import index  # local import: index owns search

    case = store.get_case(case_id)
    if case is None:
        raise KeyError(case_id)
    criteria, fp = _current_table()
    return CaseContext(
        case=case,
        documents=store.list_documents(case_id),
        fields=[field_from_row(r) for r in store.list_fields(case_id)],
        criteria=criteria,
        search_fn=lambda q, k: index.search(case_id, q, k),
        criteria_fp=fp,
    )


def _defer(item: dict[str, Any], reason: str, method: str = "none") -> Judgment:
    return Judgment(item_id=item["id"], title=str(item.get("title") or ""), verdict=Verdict.DEFER, method=method,
                    reason=reason, area=item.get("area", ""), basis=item.get("basis", ""))


# What defines a check item: a reviewer decision is made on an item as it was (criteria packs).
_DEFN_FIELDS = ("title", "method", "rule", "check", "params", "question", "evidence", "docs", "applies_if",
                "type_specific", "applies_to", "threshold")


def item_key(criteria: dict[str, Any] | None, item: dict[str, Any]) -> str | None:
    """Key of a criteria pack's item as it is defined now (its table and the fields that decide what is judged), or
    None for the built-in table and a table in the data folder (their decisions carry as before). Pack ids are
    drawn as area letter + number, so «C-03» of one pack, of another pack and of the built-in table are different
    standards, and an item edited on the criteria screen (a threshold, the words, the question) is no longer the
    item a reviewer decided: with another key the decision is dropped and asked again (basis_changes «criteria»)."""
    if not (criteria or {}).get("pack_table"):
        return None
    body = json.dumps([(criteria or {}).get("id"), {k: item.get(k) for k in _DEFN_FIELDS}], ensure_ascii=False,
                      sort_keys=True, default=str)
    return "p:" + hashlib.sha1(body.encode("utf-8")).hexdigest()[:12]


def _absent_docs(ctx: CaseContext, item: dict[str, Any]) -> list[str]:
    """Required document types to name when none of a model item's documents was submitted, else []. A paper a
    criteria pack names (`doc_names`) is found as the checks find it (checks.docs_of)."""
    from .checks import docs_of

    docs = [str(d) for d in item.get("docs") or []]
    if not docs or any(docs_of(ctx, d) for d in docs):
        return []
    required = set(ctx.criteria.get("required_docs") or [])
    return [d for d in docs if d in required] or docs


PENDING_REASON = "판정 모델이 판정하는 중"
UNFINISHED_REASON = "자동 판정을 마치지 못함 · 담당자 원문 확인"
# a placeholder an earlier session left behind while background judging is now off (model_queue.settle_leftovers)
LEFTOVER_REASON = "판정 도중 프로그램이 꺼져 모델이 판정하지 못함 · 담당자 원문 확인"
# a placeholder whose run's input moved on before the model answered, with no new run yet (model_queue: the answer
# would be for superseded documents and is never published; the row is marked `superseded`)
OUTDATED_RUN_REASON = "판정 도중 서류나 판정 기준이 바뀌어 모델이 판정하지 않음 · 다시 판정"
# ... when what moved it was a supplement or a re-judgment that failed (the reason says so instead of claiming
# that documents changed during judgment; model_queue.note_failure)
SUPPLEMENT_FAILED_REASON = "보완자료 반영이 실패해 모델이 판정하지 않음 · 보완자료를 다시 넣거나 다시 판정"
REFRESH_FAILED_REASON = "다시 판정이 실패해 모델이 판정하지 않음 · 다시 판정"


def pending_judgment(ctx: CaseContext, item: dict[str, Any]) -> Judgment:
    """Placeholder for a model item queued for the background judge. Its evidence is the passages the
    model will read, so the reviewer can already open them."""
    from . import model_judge

    try:
        evidence = model_judge.select_evidence(ctx, item)
    except Exception:  # noqa: BLE001 - evidence is a convenience here; the worker selects it again
        evidence = []
    return Judgment(item_id=item["id"], title=item["title"], verdict=Verdict.DEFER, method="model",
                    reason=PENDING_REASON, evidence=evidence, area=item.get("area", ""),
                    basis=item.get("basis", ""), pending=True, unreviewed=item.get("reviewed") is False,
                    defn=item_key(ctx.criteria, item))


# Version prefix of the decision keys written (`deciding`). A row without it was judged by an earlier
# version: basis_changes then compares verdict, guard, reason and the evidence documents and pages, so an upgrade
# keeps decisions (D-5) but never carries one onto a superseding document (F-2).
DECIDING_V = "v3"


def deciding_key(j: Judgment, identity: Callable[[str | None], str] | None = None) -> str:
    """Versioned key of what a rule verdict rests on: the deciding values (key, value, OCR mark, document type)
    and text (document type, page, text without spaces, OCR mark) of `decided_by`, else of the evidence. A
    typed part is compared by value, so a re-typed copy stating the same values gives the same key; a part read
    by OCR also carries its document's identity (`identity`: the file's hash, else the document id), because a
    decision on a scan means «I compared THIS scan with its original»; so does a merged-file hold."""
    ident = identity or (lambda doc_id: doc_id or "")
    parts = []
    for x in (j.decided_by or j.evidence):
        fv = x if isinstance(x, FieldValue) else getattr(x, "_field", None)
        if fv is not None:
            p = f"F|{fv.key}|{fv.value}|{int(bool(fv.ocr))}|{fv.doc_type or ''}"
            parts.append(p + (f"|{ident(fv.doc_id)}" if fv.ocr else ""))
        else:
            ocr = bool(getattr(x, "ocr", False))
            snippet = re.sub(r"\s+", "", getattr(x, "snippet", "") or "")
            p = f"E|{getattr(x, 'doc_type', '') or ''}|{getattr(x, 'page', '')}|{snippet}|{int(ocr)}"
            parts.append(p + (f"|{ident(getattr(x, 'doc_id', None))}" if ocr or j.guard == "merged" else ""))
    return f"{DECIDING_V}:" + hashlib.sha1("\n".join(sorted(parts)).encode("utf-8")).hexdigest()[:12]


def seen_key(case_id: str, judgments: list[dict[str, Any]] | None = None) -> str:
    """Fingerprint of what a screen showing the case's judgments was drawn from: the latest run, the input
    revision, and per row the machine reading (verdict, reason, guard, pending, evidence pages) and the reviewer
    decision. Confirm and «문구 확인함» compare it with the one the screen sent (opinion.confirm)."""
    with store._lock:  # one snapshot of the rows and the revision
        js = store.latest_judgments(case_id) if judgments is None else judgments
        rev = store.input_rev(case_id)
    rows = [[j.get("item_id"), j.get("verdict"), j.get("reason"), j.get("guard"), bool(j.get("pending")),
             (j.get("override") or {}).get("verdict"), (j.get("override") or {}).get("note"), bool(j.get("reask")),
             [[e.get("doc_id"), e.get("page")] for e in j.get("evidence") or []]] for j in js]
    payload = json.dumps([js[0]["run_id"] if js else None, rev, rows], ensure_ascii=False, sort_keys=True)
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()[:16]


def _merged_hold(ctx: CaseContext, item: dict[str, Any], j: Judgment) -> Judgment:
    """A finding that a document is missing, while a merged file seems to hold it: 판단 유보 (guard «merged»)
    citing the merged file's page, instead of a request for a document the tool itself located."""
    if not j.absent or j.verdict is Verdict.DEFER:
        return j
    inside = ctx.merged
    if not any(dt in inside for dt in j.absent):
        return j
    from .checks import doc_label
    from .rules import merged_evidence

    parts = []
    evidence: list[Evidence] = []
    for dt in j.absent:
        name = doc_label(dt, ctx.criteria.get("doc_names") or {})  # a built-in type or a paper the pack names
        if dt in inside:
            m = inside[dt]
            parts.append(f"{name} 없음 · 합본 파일 {m['filename']} {m['page']}쪽에 있을 수 있음")
            ev = merged_evidence(ctx, m)
            if ev is not None:
                evidence.append(ev)
        else:
            parts.append(f"{name} 없음")
    held = Judgment(item_id=j.item_id, title=j.title, verdict=Verdict.DEFER, method=j.method,
                    reason=" · ".join(parts) + " · 원문 확인", evidence=evidence, area=j.area, basis=j.basis,
                    guard="merged", absent=list(j.absent))
    held.decided_by = list(evidence)
    return held


def _unread_doc_hold(ctx: CaseContext, item: dict[str, Any], j: Judgment) -> Judgment:
    """The model counterpart of the rules' «not found» guard, with the same markers (rules._unread_markers): a model
    finding that the item's content is missing (보완 필요) while a document of the item's types could not be read at
    all, holds content the engine saw but did not read, or holds text read from a scan, an OCR line
    placed in no block or a page without text (as the rule items' absence guards) rests on text nobody may
    have read, so it is 판단 유보 naming the file. 충족 and 불일치 rest on text that was read and stand. The decision
    key also carries the marked files' identity: a decision taken after reading the original of one file does not
    carry onto another."""
    if j.verdict is not Verdict.SUPPLEMENT:
        return j
    from .checks import docs_of
    from .rules import _unread_markers, unread_why

    marks = [m for dt in item.get("docs") or [] for d in docs_of(ctx, str(dt)) for m in _unread_markers(d)]
    if not marks:
        return j
    files = "|".join(sorted(ctx.doc_identity(m.doc_id) for m in marks))
    key = f"{DECIDING_V}:m" + hashlib.sha1(f"{j.deciding or ''}|{files}".encode("utf-8")).hexdigest()[:12]
    return Judgment(item_id=j.item_id, title=j.title, verdict=Verdict.DEFER, method=j.method,
                    reason=f"{j.reason} · {unread_why(marks)}", probability=j.probability, probs=j.probs,
                    threshold=j.threshold, evidence=[*j.evidence, *marks], area=j.area, basis=j.basis,
                    engine=j.engine, guard="scan", deciding=key)


def _finish(item: dict[str, Any], j: Judgment, ctx: CaseContext | None = None) -> Judgment:
    j.area = j.area or item.get("area", "")
    j.basis = j.basis or item.get("basis", "")
    j.title = j.title or str(item.get("title") or "")
    # a criteria pack's item no person has reviewed yet: «검수 전» on screen, a gate blocker
    j.unreviewed = item.get("reviewed") is False
    j.defn = item_key(ctx.criteria, item) if ctx is not None else None
    if not j.pending and not j.deciding:  # a model item keys its whole input itself (model_judge.input_key)
        j.deciding = deciding_key(j, ctx.doc_identity if ctx is not None else None)
    return j


def evaluate_item(ctx: CaseContext, item: dict[str, Any], *, placeholder: bool = False) -> Judgment:
    """Judge one item. `placeholder=True` (background mode): a model item that would ask the model gets a
    pending placeholder instead; rule items and the short cuts are decided as always."""
    from . import model_judge, rules

    method = item.get("method", "rule")
    try:
        if item.get("type_specific") and item_scope_status(item, ctx.scope()) != "match":
            # code first: the case's event type is not one this item is for, so it is not judged
            return _finish(item, scope_judgment(item, ctx.scope()), ctx)
        cond = item.get("applies_if")
        if cond:
            check = rules.PRECONDITIONS.get(cond)
            if check is not None and not check(ctx, item):
                # «does not apply» is itself a «not found» finding: tri-state when the search was blind
                sources = rules.PRECONDITION_SOURCES.get(cond) or tuple(item.get("docs") or ())
                doubt = rules.absence_doubt(ctx, sources)
                if doubt:
                    j = rules.doubt_judgment(item, doubt,
                                             item.get("applies_unknown") or f"{item['title']} 해당 여부 원문 확인")
                else:
                    j = Judgment(item_id=item["id"], title=item["title"], verdict=Verdict.MET, method="rule",
                                 reason=item.get("not_applicable", "해당 없음"), area=item.get("area", ""),
                                 basis=item.get("basis", ""))
                return _finish(item, j, ctx)
        if method == "rule":
            fn = rules.RULES.get(item.get("rule", ""))
            if fn is None:
                return _finish(item, _defer(item, "판정 규칙 미구현 · 담당자 확인", "rule"), ctx)
            j = fn(ctx, item)
        elif method == "check":  # a declarative check of a criteria pack: no Python per item
            from . import checks

            fn = checks.CHECKS.get(str(item.get("check") or ""))
            if fn is None:
                return _finish(item, _defer(item, "확인 방법을 알 수 없음 · «검토 기준» 화면에서 확인", "rule"), ctx)
            j = fn(ctx, item)
        elif method == "model":
            absent = _absent_docs(ctx, item)
            # code first: with none of the item's documents submitted there is nothing to judge, and a
            # missing required document is 보완 필요 for every item (same policy as rules.py)
            if absent:
                from .checks import missing_judgment  # a pack's named paper by its label; built-in types as before

                # a named paper «없음» over unread content is held like every check's (the scan guard)
                j = rules.scan_guard(ctx, item, missing_judgment(ctx, item, absent))
            elif placeholder:
                return pending_judgment(ctx, item)
            else:
                j = _unread_doc_hold(ctx, item, model_judge.evaluate(ctx, item))
        else:
            return _finish(item, _defer(item, f"알 수 없는 판정 방식({method})"), ctx)
        j = _merged_hold(ctx, item, j)
    except Exception as e:  # noqa: BLE001 - one item must never break the run
        store.audit("judge.item_error", ctx.case_id, item["id"], actor="system", kind=type(e).__name__)
        return _finish(item, _defer(item, UNFINISHED_REASON, method), ctx)
    return _finish(item, j, ctx)


# ---- reviewer overrides across a re-run (C-c, D-4, D-5) ----------------------------------------------------

_BASIS_KEYS = ("verdict", "guard", "reason", "deciding")
_PROBABILITY = re.compile(r"확률 \d+(?:\.\d+)?(?:\(최소 \d+(?:\.\d+)?\))?")


def reason_core(reason: str | None) -> str:
    """A reason without the model's probability («확률 0.97 · 근거 …» -> «확률 · 근거 …»). The probability is
    stored on its own (Judgment.probability); a change of it alone never invalidates a reviewer decision (which
    side of the threshold it falls on shows in the verdict)."""
    return _PROBABILITY.sub("확률", reason or "")


def _ocr_docs(j: dict[str, Any]) -> list[str] | None:
    ev = j.get("evidence")
    if not isinstance(ev, list):
        return None
    return sorted({str(e.get("doc_id") or "") for e in ev if isinstance(e, dict) and e.get("ocr")})


def _evidence_refs(j: dict[str, Any]) -> list[list[Any]] | None:
    """Sorted [document id, page] of every evidence entry (a re-read keeps the document row, a supplement brings
    a new one)."""
    ev = j.get("evidence")
    if not isinstance(ev, list):
        return None
    refs = set()
    for e in ev:
        if isinstance(e, dict):
            try:
                page = int(e.get("page") or 1)
            except (TypeError, ValueError):
                page = 1
            refs.add((str(e.get("doc_id") or ""), page))
    return [list(r) for r in sorted(refs)]


def machine_basis(j: dict[str, Any]) -> dict[str, Any]:
    """The machine reading a reviewer override is made against: verdict, guard, reason without the probability,
    the versioned key of what was judged, the documents of its OCR evidence and the documents and pages of all
    its evidence."""
    out = {k: j.get(k) for k in _BASIS_KEYS}
    out["reason"] = reason_core(j.get("reason"))
    out["defn"] = j.get("defn")
    out["ocr_docs"] = _ocr_docs(j)
    out["evidence"] = _evidence_refs(j)
    return out


def _as_basis(mb: Any) -> dict[str, Any] | None:
    """`machine_before` on a placeholder: a basis dict, or (written before an earlier revision) a bare verdict, which does not
    say what the reviewer saw (basis_changes reads it as unknown)."""
    if isinstance(mb, dict):
        return mb
    return {"verdict": mb, "bare": True} if mb else None


def _basis_before(o: dict[str, Any]) -> dict[str, Any] | None:
    # a placeholder has no reading of its own, nor one closed unjudged because its input moved on (`superseded`):
    # the reading remembered when the decision was carried onto it
    if o.get("pending") or o.get("superseded"):
        return _as_basis((o.get("override") or {}).get("machine_before"))
    return machine_basis(o)


def _current_key(key: Any) -> bool:
    return isinstance(key, str) and key.startswith(f"{DECIDING_V}:")


def basis_changes(old: dict[str, Any] | None, new: dict[str, Any]) -> list[str]:
    """Which parts of the machine reading changed; ["unknown"] when the earlier reading is not known. Both
    readings with a current decision key: verdict, guard, reason (without probability) and that key. A reading
    from before an earlier revision (no current key): verdict, guard and reason, the documents of its OCR evidence, and the
    documents and pages of all its evidence, each when both readings recorded it. Without a key the reason
    of a model item says nothing about the passage («확률 · 문턱 0.80 미달» for every threshold miss), so the
    evidence identity is what tells the reading apart: an upgrade's re-read keeps the document rows (the decision
    stays), a superseding document is another row (the decision is dropped and asked again)."""
    if not old or old.get("bare"):
        return ["unknown"]
    current = _current_key(old.get("deciding")) and _current_key(new.get("deciding"))
    out = [k for k in ("verdict", "guard") if old.get(k) != new.get(k)]
    if reason_core(old.get("reason")) != reason_core(new.get("reason")):
        out.append("reason")
    if old.get("defn") != new.get("defn"):  # another pack's item of the same id, or the item was edited
        out.append("criteria")
    if current:
        if old.get("deciding") != new.get("deciding"):
            out.append("deciding")
        return out
    for key, code in (("ocr_docs", "documents"), ("evidence", "evidence")):
        if old.get(key) is not None and new.get(key) is not None and old[key] != new[key]:
            out.append(code)
    return out


def _without_helper(override: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in override.items() if k != "machine_before"}


def _drop_record(case_id: str, item_id: str, old: dict[str, Any] | None, new: dict[str, Any],
                 override: dict[str, Any], changes: list[str]) -> dict[str, Any]:
    """Audit record of a dropped override: codes only (verdict transition and what changed), no note."""
    return {"action": "judgment.override_dropped", "case_id": case_id, "target": item_id, "actor": "system",
            "detail": {"old_machine": (old or {}).get("verdict"), "new_machine": new.get("verdict"),
                       "override": {"verdict": override.get("verdict")}, "changed": changes}}


def _reask(override: dict[str, Any], changes: list[str]) -> dict[str, Any]:
    """Marker on a row whose reviewer decision was dropped: the gate asks for a new one (opinion «redecide»)."""
    return {"previous": override.get("verdict"), "changed": list(changes), "ts": store.now()}


def carry_plan(case_id: str, before: list[dict[str, Any]],
               results: list[dict[str, Any]]) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """Which reviewer overrides of the previous run carry onto the new results ({item id: override}) and the
    audit records of the ones dropped. An override carries only when the machine reading it was made against is
    unchanged (basis_changes); a dropped one leaves `reask` on the new result, and an earlier `reask` nobody has
    answered yet carries on, so the gate asks the reviewer until a new decision is recorded, even when the new
    machine verdict is 충족. A pending placeholder has no reading yet: the override is carried with the earlier
    reading in `machine_before`, and finish_pending keeps or drops it once the item is decided."""
    old = {j["item_id"]: j for j in before}
    kept: dict[str, dict[str, Any]] = {}
    drops: list[dict[str, Any]] = []
    for r in results:
        o = old.get(r["item_id"])
        if not o:
            continue
        ov = o.get("override") or {}
        if not ov.get("verdict"):
            if o.get("reask"):
                r["reask"] = o["reask"]
            continue
        was = _basis_before(o)
        clean = _without_helper(ov)
        if r.get("pending"):
            kept[r["item_id"]] = {**clean, "machine_before": was}
            continue
        changes = basis_changes(was, machine_basis(r))
        if not changes:
            kept[r["item_id"]] = clean
        else:
            drops.append(_drop_record(case_id, r["item_id"], was, r, clean, changes))
            r["reask"] = _reask(clean, changes)
    return kept, drops


# ---- run records and freshness (C-b) -------------------------------------------------------------------

OUTDATED_MSG = "이전 판이나 이전 기준표로 판정한 건입니다. 다시 판정한 뒤 확정하세요."
OUTDATED_INPUT_MSG = "판정한 뒤 서류나 추출 값이 바뀌었습니다. 다시 판정한 뒤 확정하세요."
NOT_JUDGED_MSG = "판정을 마치지 못한 건입니다. 다시 판정한 뒤 확정하세요."


def unverified_documents(case_id: str) -> list[dict[str, Any]]:
    """Current documents read before this version's OCR provenance whose re-read from the stored copy failed
    (pipeline.reread_old_documents: the copy is gone or could not be read) and that no reviewer has resolved
    (verify_documents): which of their text was read by OCR is not known, so the confirm gate names them."""
    from .pipeline import PARSE_REV

    return [d for d in store.list_documents(case_id)
            if d.get("parse_ok") and d.get("reread_error") and (d.get("parse_rev") or 0) < PARSE_REV
            and not d.get("verified_by")]


def unreadable_documents(case_id: str) -> list[dict[str, Any]]:
    """Current documents the engine could not read at all (password, damage, an unsupported variant: `parse_ok`
    0) that no reviewer has checked against the original (verify_documents). Nothing in them was used: every
    «not found» over them is held (rules._unread_markers), and the confirm gate names them («unreadable»)."""
    from .rules import unreadable

    return [d for d in store.list_documents(case_id) if unreadable(d) and not d.get("verified_by")]


class VerifyRefused(RuntimeError):
    """«원본 확인함» / «원문 대조 확인함» refused: the Korean message says what to do next; `code` (no_docs, no_rev,
    busy, changed) and `status` (400, 409) are for the screen."""

    def __init__(self, message: str, status: int, code: str) -> None:
        super().__init__(message)
        self.status, self.code = status, code


VERIFY_NO_DOCS_MSG = "확인할 서류가 정해지지 않았습니다. 화면을 새로 고친 뒤 다시 누르세요."
VERIFY_NO_REV_MSG = "화면이 어느 판정에서 그려졌는지 알 수 없습니다. 화면을 새로 고친 뒤 다시 누르세요."
VERIFY_BUSY_MSG = "다른 창에서 보완자료 반영이나 다시 판정이 진행 중입니다. 끝난 뒤 화면을 새로 고치고 다시 누르세요."
VERIFY_CHANGED_MSG = "화면을 연 뒤 서류가 바뀌었습니다. 새로 고친 화면에 나온 서류를 원본과 확인한 뒤 다시 누르세요."
# the documents the screen named are all still to be checked, but the case was judged again meanwhile
VERIFY_REJUDGED_MSG = "화면을 연 뒤 판정이 바뀌었습니다. 새로 고친 화면을 확인한 뒤 다시 누르세요."


def verify_documents(case_id: str, doc_ids: list[str] | None, rev: int | None, actor: str = "reviewer") -> list[str]:
    """«원본 확인함» / «원문 대조 확인함» for exactly the documents the screen named: the reviewer compared
    unverified documents with their originals, or read unreadable ones in their original files. `doc_ids` are the
    blocker's documents the screen showed, `rev` the input revision it was drawn at. A replay (every id already
    acknowledged on a current document of the case: a double click, a second window) is a no-op that returns [].
    Refused (VerifyRefused, audited with its code only): no documents (a missing list acknowledges nothing, 400
    «no_docs»), no revision (400 «no_rev»), another operation changing the case (409 «busy»), an id that is not a
    current unverified or unreadable document (409 «changed», «서류가 바뀌었습니다»), or a revision that moved since
    the screen was drawn while its documents are all still open (409 «changed», «판정이 바뀌었습니다»: a re-judgment, not
    a document change); checked and written under the store lock. Recorded on the documents and audited with their
    ids only. An unreadable document stays unreadable: its held items still need their own decisions."""

    def refuse(message: str, status: int, code: str) -> None:
        store.audit("doc.verify_refused", case_id, case_id, actor=actor, reasons=[code])
        raise VerifyRefused(message, status, code)

    if not doc_ids:
        refuse(VERIFY_NO_DOCS_MSG, 400, "no_docs")
    if rev is None:
        refuse(VERIFY_NO_REV_MSG, 400, "no_rev")
    with store._lock:
        if store.case_busy(case_id):
            refuse(VERIFY_BUSY_MSG, 409, "busy")
        todo = list(dict.fromkeys(doc_ids or []))
        current = {d["id"]: d for d in store.list_documents(case_id)}
        if all(i in current and current[i].get("verified_by") for i in todo):
            return []  # a replay: everything it names is already acknowledged, nothing to write
        open_ids = {d["id"] for d in [*unverified_documents(case_id), *unreadable_documents(case_id)]}
        if any(i not in open_ids for i in todo):
            refuse(VERIFY_CHANGED_MSG, 409, "changed")
        if int(rev) != store.input_rev(case_id):  # type: ignore[arg-type]
            refuse(VERIFY_REJUDGED_MSG, 409, "changed")
        for did in todo:
            store.execute("UPDATE documents SET verified_by=?, verified_at=? WHERE id=?", (actor, store.now(), did))
        store.audit("doc.provenance_verified", case_id, case_id, actor=actor, docs=todo)
    return todo


def begin_run(case_id: str, criteria_fp: str | None = None) -> str:
    """Start a judge run for the case's current input: bump the input revision (a re-judgment starts) and
    record it with the program version and the criteria fingerprint."""
    rev = store.bump_input_rev(case_id)
    return store.start_run(case_id, "judge", input_rev=rev, app_version=__version__,
                           criteria_fp=criteria_fp or criteria_fingerprint())


def freshness(case_id: str) -> dict[str, Any]:
    """Whether the case's latest judgment run still describes the current input:
    {ok, why: "" | not_judged | failed | version | criteria | input, message (Korean next step)}.
    Outdated: no run, a run that did not finish, a run by another program version (or written before runs
    recorded this), a run made with another criteria table, or documents/values changed (or a re-judgment
    started) after the run."""
    run_id = store.latest_run_id(case_id)
    run = store.get_run(run_id) if run_id else None
    if run is None:
        return {"ok": False, "why": "not_judged", "message": NOT_JUDGED_MSG}
    if run.get("status") != "done":
        return {"ok": False, "why": "failed", "message": NOT_JUDGED_MSG}
    if run.get("input_rev") is None or run.get("app_version") != __version__:
        return {"ok": False, "why": "version", "message": OUTDATED_MSG}
    try:
        fp = criteria_fingerprint()
    except CriteriaError as e:
        return {"ok": False, "why": "criteria", "message": str(e)}
    if run.get("criteria_fp") != fp:
        return {"ok": False, "why": "criteria", "message": OUTDATED_MSG}
    if int(run["input_rev"]) != store.input_rev(case_id):
        return {"ok": False, "why": "input", "message": OUTDATED_INPUT_MSG}
    return {"ok": True, "why": "", "message": ""}


def judged_with(case_id: str) -> dict[str, bool]:
    """Which table the case's latest run used: `current` (the table in force now) and `example` (the built-in
    fictional example). The mark «예시 기준(가상)» of a case follows the table it was JUDGED with: a case judged
    with the user's own standard does not become an example case when the example is put back in force, and the
    other way round. A case never judged counts as judged with the table in force."""
    try:
        now_fp, table = criteria_fingerprint(), load_criteria()
    except CriteriaError:
        return {"current": False, "example": False}
    run = store.get_run(store.latest_run_id(case_id) or "") or {}
    run_fp = run.get("criteria_fp")
    if not run_fp or run_fp == now_fp:
        return {"current": True, "example": bool(table.get("example"))}
    name = get_settings().criteria_file
    try:
        builtin_fp, builtin = criteria_fingerprint(name), load_criteria(name)
    except CriteriaError:
        return {"current": False, "example": False}
    return {"current": False, "example": run_fp == builtin_fp and bool(builtin.get("example"))}


def run_case(case_id: str, background: bool | None = None) -> list[dict[str, Any]]:
    """Judge every item for a case and store the run. Returns Judgment dicts.
    Reviewer overrides from the previous run are carried over when still valid (carry_plan).

    background None follows docassist.model_queue (off unless the app turned it on). With background on,
    model items that would ask the model are stored as pending placeholders and queued for the worker.
    Any background work still running for the case's older run is cancelled first: this run replaces it,
    and a synchronous run would otherwise wait behind it for the model. If this run fails before it is saved,
    the old run's job comes back (model_queue.resume); since this run had already moved the input revision, the
    job does not publish model answers for it but closes its pending items as 판단 유보 naming the failed re-judgment
    (model_queue.note_failure). Once it is saved, its own pending items are queued even if a later step
    fails.

    One run of a case at a time (store.case_operation: a second «다시 판정» waits for the first). The input
    revision is bumped first: from now on the previous run no longer confirms an opinion, even while this run
    is still judging. The revision is checked again when the results are saved: a run whose input changed
    meanwhile is not published (status «superseded»), so results for a superseded revision never become the
    case's judgments; the later revision's own run does."""
    from . import model_queue

    with store.case_operation(case_id, "judge"):
        model_queue.cancel(case_id)
        try:
            bg = model_queue.enabled() if background is None else bool(background)
            rev = store.bump_input_rev(case_id)
            ctx = build_context(case_id)
            run_id = store.start_run(case_id, "judge", input_rev=rev, app_version=__version__,
                                     criteria_fp=ctx.criteria_fp)
            results: list[dict[str, Any]] = []
            saved = False
            try:
                results = [evaluate_item(ctx, item, placeholder=bg).to_dict()
                           for item in ctx.criteria.get("items", [])]
                with store._lock:  # the revision check, the overrides read and the save as one step
                    if store.input_rev(case_id) != rev:
                        store.finish_run(run_id, "superseded", "input changed while judging")
                        store.audit("judge.run_superseded", case_id, run_id, actor="system", input_rev=rev)
                        model_queue.resume(case_id)  # the previous run stays the latest: its pending work goes on
                        return results
                    kept, drops = carry_plan(case_id, store.latest_judgments(case_id), results)
                    store.save_judgments(case_id, run_id, results, overrides=kept)
                    saved = True
                for rec in drops:
                    store.audit(rec["action"], case_id, rec["target"], actor="system", **rec["detail"])
                store.merge_case_meta(case_id, scope=ctx.scope())  # the banner states what this run judged
                waiting = sum(1 for r in results if r.get("pending"))
                store.finish_run(run_id, "done",
                                 f"{len(results)} items" + (f", {waiting} queued for the model" if waiting else ""))
            except Exception as e:
                store.finish_run(run_id, "error", type(e).__name__)
                raise
            finally:
                if saved and any(r.get("pending") for r in results):  # the new run is the latest: give it its job
                    model_queue.submit(case_id, run_id)
        except Exception:
            # the old run's job comes back; the revision this run moved makes it close its rows naming the failure
            model_queue.note_failure(case_id, store.case_busy(case_id))
            model_queue.resume(case_id)  # nothing queued for the latest run (the old one if this was not saved)
            raise
    return results


def decide_pending(ctx: CaseContext, row: dict[str, Any]) -> dict[str, Any]:
    """Phase 2 of a background run: the model's judgment (Judgment dict) for a placeholder row."""
    item = next((it for it in ctx.criteria.get("items", []) if it.get("id") == row["item_id"]), None)
    if item is None:  # the criteria table changed after the run: nothing to ask the model
        return unfinished_result(row)
    if item_key(ctx.criteria, item) != row.get("defn"):
        # another table's item of the same id, or the item was edited after the run: its answer is not this row's
        return unfinished_result(row, OUTDATED_RUN_REASON)
    return evaluate_item(ctx, item).to_dict()


def unfinished_result(row: dict[str, Any], reason: str = UNFINISHED_REASON) -> dict[str, Any]:
    """판단 유보 for a person in place of a placeholder the model could not decide. The placeholder's evidence
    stays, so the reviewer can open the passages the model would have read."""
    j = Judgment(item_id=row["item_id"], title=row.get("title", ""), verdict=Verdict.DEFER, method="model",
                 reason=reason, area=row.get("area", ""), basis=row.get("basis", ""),
                 unreviewed=bool(row.get("unreviewed")), defn=row.get("defn")).to_dict()
    j["evidence"] = list(row.get("evidence") or [])
    return j


def finish_pending(case_id: str, judgment_id: int, result: dict[str, Any], decided: bool = True) -> bool:
    """Write the result into its placeholder row (same id, so a screen refresh shows it at once).
    An override carried onto the placeholder is kept only when the result's machine reading (verdict, guard,
    reason without probability, decision key) is the one the reviewer saw (`machine_before`); otherwise it is
    dropped, audited (codes only), and the row gets `reask` so the gate asks again even when the result is 충족.
    A `reask` the placeholder carried (an earlier dropped decision nobody answered) stays on the result.
    `decided` is kept for callers: a result without a model verdict (a failed job, leftovers of an earlier
    session) reads «자동 판정을 마치지 못함», which is not the reading the reviewer saw, so it drops a carried
    override the same way. Payload, override and audit commit together (one transaction). False when the row is
    no longer pending. Callers hold store._lock together with their own «still the latest run» check."""
    cur = store.get_judgment(judgment_id)
    if cur is None or not cur.get("pending"):
        return False
    ov = cur.get("override")
    keep: dict[str, Any] | None = None
    audit: dict[str, Any] | None = None
    result = dict(result)
    if ov:
        was = _as_basis(ov.get("machine_before"))
        changes = basis_changes(was, machine_basis(result))
        if not changes:
            keep = _without_helper(ov)
        else:
            audit = _drop_record(case_id, cur["item_id"], was, result, ov, changes)
            result["reask"] = _reask(ov, changes)
    elif cur.get("reask"):
        result["reask"] = cur["reask"]
    store.settle_judgment(judgment_id, result, keep, audit)
    return True


def has_pending(judgments: list[dict[str, Any]]) -> bool:
    """True while any item of the run still waits for the background judge (with or without override)."""
    return any(j.get("pending") for j in judgments)


def summarize(judgments: list[dict[str, Any]]) -> dict[str, int]:
    """Counts per verdict, honouring reviewer overrides. A placeholder still waiting for the model is not a
    verdict: it counts as `pending` (not as 판단 유보), so the verdict counts plus `pending` add up to `total`.
    A placeholder that carries a reviewer override counts with the override's verdict. `unfinished` counts
    every placeholder, with or without override: the screen polls and the opinion waits while it is above 0."""
    counts = {v.value: 0 for v in Verdict}
    pending = unfinished = 0
    for j in judgments:
        ov = (j.get("override") or {}).get("verdict")
        if j.get("pending"):
            unfinished += 1
            if not ov:
                pending += 1
                continue
        v = ov or j["verdict"]
        counts[v] = counts.get(v, 0) + 1
    counts["total"] = len(judgments)
    counts["pending"] = pending
    counts["unfinished"] = unfinished
    return counts
