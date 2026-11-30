"""Per-document-type value extraction (서류별 항목 추출 규칙).

Owner: stream S1. Contract: `extract_case(case_id) -> list[FieldValue]`, reading the
masked blocks in the store. Personal values (kind "pii" in models.FIELD_KEYS) are
extracted for comparison/autofill decisions but their `value` stays masked.

Three kinds of rules, all code (no model):
  1. «label: value» inside paragraphs (several labels may share one block),
  2. table rows («참가 인원 | 120명») and header tables (성명 | 역할 | 이수 교육, 세부 프로그램 | ...),
  3. free-text patterns («참가 인원 100명 기준», «운영요원 4명», «안전요원 2명»).
The same key from several documents is expected (plan 120 vs staffing basis 100); conflicts
are kept so the rules can show them. Text the engine recognised by OCR carries lower confidence and
`FieldValue.ocr`, which the rules' scan guard reads. Provenance is per value and comes from positions: a
value is OCR when its block was read by OCR, when its raw text lies in (or overlaps) an OCR span of its block
(`Block.ocr_spans`, placed by kordoc_bridge._mark_ocr from the OCR line boxes, also for a line split over two
paragraphs), when a section value joins any such line, and when a date written without a year took its year
from OCR text. The same characters typed elsewhere on the page do not make a value OCR (no page-wide
string comparison). `text_ocr` answers the same question for rule evidence (rules._block_ev).

Insurance documents also give the values that identify the certificate (policy number, insurer, insured;
models.RECORD_KEYS), so a typed copy is recognised only as a copy of the same record (judge.same_record). A
policy number needs digits; a placeholder word after the label («별첨 참조», «해당 없음») is no number.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any, Callable, Iterable

from . import pii, store
from .models import FIELD_KEYS, Block, FieldValue

BLOCK_STYLE_SQL = """
CREATE TABLE IF NOT EXISTS block_style (
    doc_id TEXT, page INTEGER, seq INTEGER, styled INTEGER,
    PRIMARY KEY (doc_id, page, seq)
);
"""
store.register_schema(BLOCK_STYLE_SQL)

OCR_FACTOR = 0.6  # values read from OCR text (kordoc --ocr-lines, see kordoc_bridge._mark_ocr)
CONF_TABLE_ROW = 0.95
CONF_LABEL = 0.9
CONF_TABLE_HEADER = 0.88
CONF_SECTION = 0.9
CONF_PATTERN = 0.8


# ---- OCR flags -----------------------------------------------------------------

def record_block_styles(doc_id: str, blocks: Iterable[Block]) -> None:
    """Remember which blocks had no font style (usually OCR text) for confidence, and correct the block
    kinds the layout analysis gets wrong (see `layout_kind`) in the store and on the given blocks, so
    extraction, evidence passages and the document view all see the same structure. Runs at ingest,
    right after the masked blocks are stored."""
    blocks = list(blocks)
    fixed: list[tuple[str, str, int, int]] = []
    for b in blocks:
        k = layout_kind(b.kind, b.text)
        if k != b.kind:
            b.kind = k
            fixed.append((k, doc_id, b.page, b.seq))
    with store.connect() as c:
        c.executescript(BLOCK_STYLE_SQL)
        c.execute("DELETE FROM block_style WHERE doc_id=?", (doc_id,))
        c.executemany(
            "INSERT OR REPLACE INTO block_style(doc_id, page, seq, styled) VALUES (?,?,?,?)",
            [(doc_id, b.page, b.seq, 1 if b.styled else 0) for b in blocks],
        )
        if fixed:
            c.executemany("UPDATE blocks SET kind=? WHERE doc_id=? AND page=? AND seq=?", fixed)


def _unstyled(doc_id: str) -> set[tuple[int, int]]:
    with store.connect() as c:
        c.executescript(BLOCK_STYLE_SQL)
        return {(r["page"], r["seq"]) for r in c.execute(
            "SELECT page, seq FROM block_style WHERE doc_id=? AND styled=0", (doc_id,))}


# ---- normalisers -----------------------------------------------------------------

_YMD = r"(?:(?P<{p}y>20\d{{2}})\s*(?:[./-]|년)\s*)?(?P<{p}m>\d{{1,2}})\s*(?:[./-]|월)\s*(?P<{p}d>\d{{1,2}})(?!\d)\s*(?:일|\.)?"
_END = (r"(?:(?:(?P<by>20\d{2})\s*(?:[./-]|년)\s*)?(?P<bm>\d{1,2})\s*(?:[./-]|월)\s*)?(?P<bd>\d{1,2})(?!\d)\s*(?:일|\.)?")
_RANGE_RE = re.compile(_YMD.format(p="a") + r"(?:\s*(?:~|∼|〜|–|—|-|부터)\s*" + _END + ")?")
_COUNT_RE = re.compile(r"(\d[\d,]*)\s*(?:명|인)(?![가-힣])")
_MONEY_RE = re.compile(r"\d[\d,.]*\s*(?:억|천만|백만|십만|만|천)(?:\s*\d[\d,.]*\s*(?:천만|백만|십만|만|천))*\s*원?|\d[\d,]*\s*원")
_MONEY_UNITS = {"억": 10**8, "천만": 10**7, "백만": 10**6, "십만": 10**5, "만": 10**4, "천": 10**3, "": 1}
_TIME_RE = re.compile(r"(\d{1,2})\s*:\s*(\d{2})\s*(?:~|-|–)\s*(\d{1,2})\s*:\s*(\d{2})")


def _iso(y: int, m: int, d: int) -> str | None:
    try:
        return date(y, m, d).isoformat()
    except ValueError:
        return None


def parse_date_range(text: str, default_year: int | None = None) -> tuple[str, str, str] | None:
    """«2026. 10. 14.~10. 16.» -> ("2026-10-14", "2026-10-16", raw). The year (and month)
    of the start carries over to the end. A single date gives start == end."""
    for m in _RANGE_RE.finditer(text or ""):
        y = int(m.group("ay")) if m.group("ay") else default_year
        if y is None:
            continue
        start = _iso(y, int(m.group("am")), int(m.group("ad")))
        if start is None:
            continue
        end = start
        if m.group("bd"):
            by = int(m.group("by")) if m.group("by") else y
            bm = int(m.group("bm")) if m.group("bm") else int(m.group("am"))
            end = _iso(by, bm, int(m.group("bd")))
            if end is None:
                continue
            if end < start and not m.group("by"):  # «12. 30.~1. 2.» crosses the year
                end = _iso(by + 1, bm, int(m.group("bd"))) or end
        return start, end, m.group(0).strip()
    return None


def parse_count(text: str) -> int | None:
    m = _COUNT_RE.search(text or "")
    return int(m.group(1).replace(",", "")) if m else None


def parse_money(text: str) -> tuple[int, str] | None:
    """«1억 원» -> 100000000, «9천만 원», «500만 원», «1억 5천만 원», «100,000,000원»."""
    m = _MONEY_RE.search(text or "")
    if not m:
        return None
    s = m.group(0).replace(",", "").replace(" ", "")
    total = 0.0
    for num, unit in re.findall(r"(\d+(?:\.\d+)?)(억|천만|백만|십만|만|천)?", s):
        total += float(num) * _MONEY_UNITS[unit or ""]
    return (int(round(total)), m.group(0).strip()) if total > 0 else None


def _clean_text(value: str, limit: int = 80) -> str:
    v = re.sub(r"\s+", " ", value or "").strip(" ,.;·-")
    return v[:limit]


def _application_kind(value: str) -> str:
    if "변경" in value:
        return "변경"
    if "신규" in value:
        return "신규"
    return _clean_text(value, 20)


# ---- event type written as a box list -------------------------------------------------
#
# Forms often list every type with a box: «■체험형 □야외형 □거리형», «☑실내형 ☐야외형», «체험형(V) 야외형»,
# «[ ] 체험형  [V] 야외형». Only the ticked labels are the stated type, read whole with their qualifiers
# («■일반단체 야외형», «■야외형 아님»). Which side of its label a mark sits on is decided by position: a mark
# before the first option means marks precede their labels, a mark after the last option means they follow;
# both or neither is unclear. With boxes but nothing ticked the type is not stated. Several ticked event
# types, or unclear marks, give a value the scope guard holds (TYPE_SEVERAL, TYPE_UNCLEAR). Text without any
# recognised box mark is kept as written when it names one event type (and one participant group) and carries
# no other mark; with symbol-font glyphs, O/X letters or other unknown marks next to its options, or with several
# types named and no mark at all (marks drawn as shapes are lost), it is unclear too.

TYPE_UNCLEAR = "선택 표시 불명확"   # marks on both sides of the options (or only between them)
TYPE_SEVERAL = "여러 유형 선택"     # more than one event type ticked
# «야외형 아님», «야외형 제외», «해당 없음», «비야외형», «비 야외형»: a negated type never matches (judge.type_matches)
NEGATION = re.compile(r"아님|아닌|아니|제외|미해당|비해당|해당\s*(?:없|안\s*됨)"
                      r"|(?<![가-힣])(?:비|非)\s*(?:야외|일반|단체|실내|거리|체험|[가-힣]*형)")
# event type families and participant groups, by the word a label contains (judge.case_scope compares them)
TYPE_FAMILY = {"야외": "야외형", "실내": "실내형", "거리": "거리형", "체험": "체험형"}
GROUP_FAMILY = {"일반단체": "일반단체", "개인": "개인", "가족": "가족"}

# A participant group word (lead decision J-8): every occurrence names its group except inside the three
# compounds that name none, «개인정보», «개인별» and «가족관계» («개인정보 수집 동의», «가족관계증명서»); «가족단위»,
# «가족동반», «가족참여», «개인참여», «개인신청» … name a group again (the safe direction: two groups named make the type
# unclear, held).
_GROUP_WORD = re.compile(r"(일반\s*단체|개인(?!\s*(?:정보|별))|가족(?!\s*관계))")
# an option of a type list: a type («야외형») or group word («일반단체»), and every participant group of GROUP_FAMILY
# («가족», «개인 참가») even without «형/단체» («일반단체 가족 야외형» names two groups), standing alone
_TYPE_OPTION = re.compile(r"[가-힣]+(?:형|단체)|개인\s*참가|" + _GROUP_WORD.pattern)
_TICK_CHARS = "■☑☒▣✓✔√◉"          # not «●»: that is the personal-data mask (pii.MASK)
_EMPTY_CHARS = "□☐○◯"
_TICK_MARK = "VvOo○✓✔√■☑"           # inside «» or «[ ]»; «X» means «no»
# a box symbol, or a bracket holding nothing or one mark character (never a word: «(일반단체)», «(주)»)
_MARK = re.compile(rf"[{_TICK_CHARS}{_EMPTY_CHARS}]|[(\[]\s*([VvOo○✓✔√■☑Xx×]?)\s*[)\]]")


def _families(label: str, table: dict[str, str]) -> set[str]:
    if NEGATION.search(label or ""):
        return set()
    flat = re.sub(r"\s+", "", label or "")
    return {fam for word, fam in table.items() if word in flat}


def type_families(label: str) -> set[str]:
    """Event types a label states («일반단체 야외형» -> {야외형}); none for a negated label."""
    return _families(label, TYPE_FAMILY)


def group_families(label: str) -> set[str]:
    """Participant groups a label states, each word standing alone (`_GROUP_WORD`: «개인정보 수집 동의» names none);
    none for a negated label."""
    if NEGATION.search(label or ""):
        return set()
    return {GROUP_FAMILY[re.sub(r"\s+", "", m.group(1))] for m in _GROUP_WORD.finditer(label or "")}


def _ticked(m: re.Match) -> bool:
    inner = m.group(1)
    return m.group(0) in _TICK_CHARS if inner is None else bool(inner) and inner in _TICK_MARK


def _label(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip(" ,/·;|:-")


# Marks the reader does not know: glyphs of the private-use areas (a symbol font's boxes reach the text
# layer as U+F0A8, U+F0FE, ...), and a short token right before or after an option that is not text: one or two
# characters, none of them Hangul, a digit or a separator or bullet (a Latin-1 or Latin letter a symbol font draws
# as a box, Wingdings «þ ¨ ý», Wingdings 2 «R £»; a lone O/X/V; ◇◆●✗✘). Such a mark, or a value naming more than
# one event type (or participant group) without any mark (the marks were drawn as shapes and lost), means the
# selected option cannot be told: unclear.
_PUA = re.compile("[\ue000-\uf8ff\U000f0000-\U000ffffd\U00100000-\U0010fffd]")
# separators and bullets that are no box mark («☞», «▸» too)
_SEPARATORS = frozenset(",/·・‧∙•◦:;|()[]{}<>.~-–—'\"&+*※▶▷►▸▹→⇒☞☜")
_BEFORE = re.compile(r"([^\s가-힣ㄱ-ㆎ]+)\s*$")   # Hangul syllables and jamo (the bullet «ㅇ») are text
_AFTER = re.compile(r"\s*([^\s가-힣ㄱ-ㆎ]+)")


def _numeric(ch: str) -> bool:
    """A digit or another numeral (Roman «Ⅱ», circled «①»): numbering or a qualifier, never a box."""
    import unicodedata

    return ch.isdigit() or unicodedata.numeric(ch, None) is not None


def _odd_mark(token: str | None, word: bool = False) -> bool:
    """Whether a short token next to an option may be a mark the reader does not know (a box drawn by a symbol font,
    O/X/V letters, ◇◆). Not a mark: numerals («1.», «Ⅱ»), separators and bullets («☞», «▶», «•», «-», «※»),
    a Latin letter numbering an item («A.», «a)»), and Latin letters that begin a word with the Hangul right after
    them (`word`: «A코스», «B동»)."""
    t = (token or "").strip()
    if not t or len(t) > 2:
        return False
    if any(_numeric(ch) for ch in t):
        return False
    if all(ch in _SEPARATORS for ch in t):
        return False
    if re.fullmatch(r"[A-Za-z][.)]", t):
        return False
    return not (word and re.fullmatch(r"[A-Za-z]{1,2}", t))


def _unknown_marks(v: str, opts: list[re.Match]) -> bool:
    """A value without recognised marks that still carries marks: a private-use glyph anywhere, or an odd short
    token (`_odd_mark`) right before or after one of its options."""
    if _PUA.search(v):
        return True
    for o in opts:
        before, after = _BEFORE.search(v[:o.start()]), _AFTER.match(v[o.end():])
        word = bool(after) and bool(re.match(r"[가-힣]", v[o.end() + after.end():o.end() + after.end() + 1]))
        if _odd_mark(before.group(1) if before else None) or _odd_mark(after.group(1) if after else None, word):
            return True
    return False


def read_marks(value: str, option: re.Pattern) -> tuple[str, list[str]]:
    """A list of options with box marks, read by position (the shared mark reader: event types, and since an earlier revision
    the answers of D-02 «구청 협의 여부: □예 ■아니오»): (state, ticked labels). ticked [labels] | none [] (boxes and
    nothing ticked, or no option at all) | unclear [] (marks on both sides of the options, or only between them).
    `option` finds the option words; a label runs from its mark to the next mark (marks before their options) or
    from the previous mark to its own (marks after them)."""
    v = (value or "").strip()
    marks = list(_MARK.finditer(v))
    # an option word inside a mark («(O)») is the mark itself
    opts = [o for o in option.finditer(v) if not any(m.start() < o.end() and o.start() < m.end() for m in marks)]
    if not opts:
        return "none", []
    before = any(m.end() <= opts[0].start() for m in marks)
    after = any(m.start() >= opts[-1].end() for m in marks)
    if before == after:
        return "unclear", []
    pairs = []
    for i, m in enumerate(marks):
        if before:  # the label runs from the mark to the next mark
            end = marks[i + 1].start() if i + 1 < len(marks) else len(v)
            pairs.append((m, v[m.end():end]))
        else:       # the label runs from the previous mark to this one
            pairs.append((m, v[marks[i - 1].end() if i else 0:m.start()]))
    labels = list(dict.fromkeys(_label(t) for m, t in pairs if _ticked(m) and _label(t)))
    return ("ticked", labels) if labels else ("none", [])


def has_marks(value: str) -> bool:
    """Whether the text carries a recognised box mark («□ ■ ☑  [V]» …)."""
    return bool(_MARK.search(value or ""))


def read_type_list(value: str) -> tuple[str, list[str]]:
    """(state, labels): plain [text] (no box marks, one event type) | ticked [labels] | none [] (boxes, nothing
    ticked, or no option at all) | several [labels] (more than one event type ticked) | unclear [] (the mark
    side cannot be told, marks the reader does not know, or several types or participant groups named with no
    mark at all)."""
    v = (value or "").strip()
    opts = list(_TYPE_OPTION.finditer(v))
    if not _MARK.search(v):
        if _unknown_marks(v, opts):
            return "unclear", []
        types = {f for o in opts for f in type_families(o.group(0))}
        groups = {g for o in opts for g in group_families(o.group(0))}
        if len(types) > 1 or len(groups) > 1:
            return "unclear", []
        return "plain", [v]
    state, labels = read_marks(v, _TYPE_OPTION)
    if state == "ticked" and len({f for lab in labels for f in type_families(lab)}) > 1:
        return "several", labels
    return state, labels


def ticked_types(value: str) -> str:
    """The ticked labels of a box list joined with « · » («[ ] 체험형 [V] 야외형» -> «야외형»); "" when boxes are
    there but none is ticked; «여러 유형 선택(…)» / «선택 표시 불명확(…)» when several types are ticked or the
    marks cannot be read (never a type, judge.type_matches); the text itself when it has no box marks."""
    v = (value or "").strip()
    if v.startswith((TYPE_UNCLEAR, TYPE_SEVERAL)):  # already read (a stored value)
        return v
    state, labels = read_type_list(v)
    if state == "plain":
        return labels[0]
    if state == "unclear":
        shown = _PUA.sub("?", re.sub(r"\s+", " ", v))[:60]  # a symbol-font glyph shows as «?», never as a box
        return f"{TYPE_UNCLEAR}({shown})"
    if state == "several":
        return f"{TYPE_SEVERAL}({' · '.join(labels)})"
    return " · ".join(labels)


_POLICY_AFFIX = re.compile(r"^\s*제\s*|\s*호\s*$")


def policy_number(text: str) -> str | None:
    """A certificate or policy number as written after its label, normalised (no spaces or separators, upper
    case), or None when the text is not a number: a Hangul word («별첨 참조», «해당 없음», «단체») or a trailing
    note identifies nothing, nor does a placeholder («N/A», «-», «0000»), and two certificates that both say
    «별첨 참조» are not the same record (judge.CaseContext.same_record, which also needs the same insurer). It
    needs at least four digits, or digits and letters together (four characters or more), and not one character
    repeated. The affixes of «제2026-0001호» are not words."""
    t = _POLICY_AFFIX.sub("", text or "")
    if re.search(r"[가-힣]", t):
        return None
    n = re.sub(r"[\s\-–—./·:]", "", t).upper()
    if not re.fullmatch(r"[0-9A-Z]+", n or "-") or len(set(n)) == 1:
        return None
    digits = sum(ch.isdigit() for ch in n)
    if digits >= 4 or (digits and re.search(r"[A-Z]", n) and len(n) >= 4):
        return n
    return None


def _bool_joined(value: str) -> str | None:
    v = value.replace(" ", "")
    if any(w in v for w in ("미가입", "아니오", "없음")):
        return "false"
    if any(w in v for w in ("가입", "예", "있음", "O", "○")):
        return "true"
    return None


# ---- label table -----------------------------------------------------------------

# label group -> synonyms (matched with flexible spaces; the longest synonym wins)
LABELS: dict[str, tuple[str, ...]] = {
    "org_name": ("기관명", "운영 기관", "운영기관", "신청 기관", "신청기관", "주최 기관"),
    "application_kind": ("신청 구분", "신청구분"),
    "event_name": ("행사명", "행사 명"),
    "event_type": ("행사 유형", "행사유형", "행사 형태", "행사형태", "운영 형태", "운영형태"),
    "target": ("참가 대상", "참가대상", "참여 대상", "참여대상"),
    "participants": ("참가 인원", "참가인원", "참여 인원", "참여인원", "참가 예정 인원"),
    "period": ("행사 기간", "행사기간", "운영 기간", "운영기간", "행사 일시", "행사일시"),
    "venue": ("행사 장소", "행사장소"),
    "setup": ("설치 위치", "설치위치", "임시 시설물", "임시시설물"),
    "manager_contact": ("현장 책임자 연락처", "현장책임자 연락처", "현장 책임자 전화번호", "책임자 연락처"),
    "manager": ("현장 책임자", "현장책임자", "책임자"),
    "insurance_period": ("보장 기간", "보장기간", "보험 기간", "보험기간"),
    "insurance_joined": ("보험 가입 여부", "보험 가입", "보험가입"),
    "person_limit": ("대인 배상(1인당)", "대인 배상", "대인배상", "대인 1인당", "1인당 보장 금액"),
    "staffing_basis": ("배치 기준 인원", "기준 인원"),
    "staff": ("운영요원 수", "운영요원수", "운영요원 인원"),
    "safety": ("안전요원 수", "안전요원", "안전 요원", "안전관리 인력"),
    "qualifications": ("운영요원 이수 교육", "운영요원 이수교육"),
    # which certificate (insurance documents only; models.RECORD_KEYS)
    "policy_no": ("증권 번호", "증권번호", "증서 번호", "증서번호", "보험증권 번호", "보험증권번호", "증명서 번호",
                  "증명서번호"),
    "insurer": ("보험사", "보험 회사", "보험회사", "보험사명"),
    "insured": ("피보험자", "피보험자명"),
}
_SYN_TO_GROUP: dict[str, str] = {}
for _g, _syns in LABELS.items():
    for _s in _syns:
        _SYN_TO_GROUP[re.sub(r"\s+", "", _s)] = _g
_ALL_SYNS = sorted({s for syns in LABELS.values() for s in syns}, key=len, reverse=True)
_LABEL_ALT = "|".join(re.escape(s).replace(r"\ ", r"\s*") for s in _ALL_SYNS)
_LABEL_COLON_RE = re.compile(rf"(?<![가-힣A-Za-z0-9])(?P<label>{_LABEL_ALT})\s*[:：]\s*")


def _norm(s: str) -> str:
    return re.sub(r"[\s□ㅇ○•·*▶■◦\-:：]", "", s or "")


def _group_of_label(label: str) -> str | None:
    n = _norm(label)
    if n in _SYN_TO_GROUP:
        return _SYN_TO_GROUP[n]
    # «대인 배상(1인당)» style labels with a suffix in brackets
    for syn in sorted(_SYN_TO_GROUP, key=len, reverse=True):
        if n.startswith(syn) and (len(n) == len(syn) or n[len(syn)] in "(（[") :
            return _SYN_TO_GROUP[syn]
    return None


def is_field_label(text: str) -> bool:
    """Whether a text (a table cell) is one of the known field labels («현장 책임자», «참가 인원», «대인 배상(1인당)»)."""
    return _group_of_label(text or "") is not None


Emit = Callable[..., None]


def _apply_group(group: str, value: str, emit: Emit, ctx: dict[str, Any]) -> None:
    """Turn one «label: value» into field values. `emit(key, value, raw, factor=1.0)`."""
    v = value.strip()
    if not v:
        return
    if group == "period" or group == "insurance_period":
        r = parse_date_range(v, ctx.get("year"))
        if r:
            a, b = ("period_start", "period_end") if group == "period" else ("insurance_start", "insurance_end")
            # a date written without a year took the document's year: read from a scan, the date is too
            inherited = bool(ctx.get("year_ocr")) and not re.search(r"20\d{2}", r[2])
            emit(a, r[0], r[2], ocr=inherited)
            emit(b, r[1], r[2], ocr=inherited)
            if group == "insurance_period":
                emit("insurance_joined", "true", r[2], 0.95)
    elif group == "participants":
        n = parse_count(v)
        if n is not None:
            key = "staffing_basis" if re.search(r"\d\s*명\s*기준", v) else "participants"
            emit(key, str(n), _COUNT_RE.search(v).group(0))
    elif group in ("staffing_basis", "staff", "safety"):
        n = parse_count(v)
        if n is not None:
            key = {"staffing_basis": "staffing_basis", "staff": "staff_count", "safety": "safety_staff_count"}[group]
            emit(key, str(n), _COUNT_RE.search(v).group(0))
    elif group == "person_limit":
        m = parse_money(v)
        if m:
            emit("insurance_person_limit", str(m[0]), m[1])
    elif group == "insurance_joined":
        b = _bool_joined(v)
        if b:
            emit("insurance_joined", b, _clean_text(v, 20))
    elif group == "manager":
        name = re.match(rf"([가-힣]{{1,2}}{pii.MASK}+|[가-힣]{{2,4}})(?![가-힣])", v)
        rest = v
        # «현장 책임자: 지정 예정», «현장 책임자: 미정» name nobody
        if name and name.group(1) in _NO_PERSON:
            return
        if name:
            emit("manager_name", pii.mask_value(name.group(1)), name.group(1))
            rest = v[name.end():]
        contact = re.search(rf"[{pii.MASK}\d][{pii.MASK}\d\-\s]{{7,}}[{pii.MASK}\d]", rest)
        if contact:
            emit("manager_contact", pii.mask_value(contact.group(0), "contact"), contact.group(0))
    elif group == "manager_contact":
        contact = re.search(rf"[{pii.MASK}\d][{pii.MASK}\d\-\s]{{7,}}[{pii.MASK}\d]", v)
        if contact:
            emit("manager_contact", pii.mask_value(contact.group(0), "contact"), contact.group(0))
    elif group == "application_kind":
        emit("application_kind", _application_kind(v), _clean_text(v, 20))
    elif group == "setup":
        emit("setup_plan", _clean_text(v, 120), _clean_text(v, 120), 0.95)
    elif group == "qualifications":
        emit("staff_qualifications", _clean_text(v, 120), _clean_text(v, 120))
    elif group in ("policy_no", "insurer", "insured"):
        t = _clean_text(v, 60)
        # a masked value (●) identifies nothing: two different records would compare equal
        if ctx.get("doc_type") != "insurance" or not t or pii.MASK in t:
            return
        if group == "policy_no":
            n = policy_number(t)
            if n:
                emit("insurance_policy_no", n, t)
        else:
            emit(group, t, t)
    else:  # plain text keys
        key = {"org_name": "org_name", "event_name": "event_name", "event_type": "event_type",
               "target": "target", "venue": "venue"}[group]
        t = _clean_text(re.split(r"\s{2,}|\(", v)[0] if group in ("venue", "event_name") else v)
        if group == "event_type":  # a box list states only its ticked options (none ticked: not stated)
            ticked = ticked_types(t)
            if ticked:
                emit(key, ticked, t)
        elif t:
            emit(key, t, t)


# Words written where a name is expected that name nobody.
_NO_PERSON = {"지정", "미정", "추후", "없음", "예정", "미지정", "별도", "협의"}
# The short labels («책임자», «책임자 연락처») are the label of the person in charge of the event only when they
# stand alone. With a word in front («프로그램별 책임자», «안전관리 책임자», «응급 조치 책임자») they name the
# person of one task, who is not the «현장 책임자» the standard asks for.
_BARE_MANAGER = {"책임자", "책임자연락처"}


def _label_values(text: str) -> list[tuple[str, str]]:
    """All «label: value» pairs in a text; a value runs until the next label or line end."""
    out = []
    for line in text.split("\n"):
        ms = list(_LABEL_COLON_RE.finditer(line))
        for i, m in enumerate(ms):
            end = ms[i + 1].start() if i + 1 < len(ms) else len(line)
            group = _group_of_label(m.group("label"))
            if group and _norm(m.group("label")) in _BARE_MANAGER:
                # a word joined to the label in front of it qualifies it; text that ends a previous
                # «label: value» pair (two or more spaces, a comma, a bar) does not
                before = line[ms[i - 1].end() if i else 0:m.start()]
                if re.search(r"[가-힣A-Za-z] ?$", before):
                    continue
            if group:
                out.append((group, line[m.end():end]))
    return out


# ---- free-text patterns ------------------------------------------------------------

_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("staffing_basis", re.compile(r"(?:참가\s*인원\s*)?(\d[\d,]*)\s*명\s*기준")),
    ("participants", re.compile(r"참가\s*인원\s*(\d[\d,]*)\s*명(?!\s*기준)")),
    ("staff_count", re.compile(r"(?<![가-힣])운영요원\s*(\d+)\s*명")),
    ("safety_staff_count", re.compile(r"안전\s*요원\s*(\d+)\s*명|안전관리\s*인력\s*(\d+)\s*명")),
]


def _pattern_values(text: str, emit: Emit) -> None:
    for key, pat in _PATTERNS:
        for m in pat.finditer(text):
            num = next(g for g in m.groups() if g)
            emit(key, str(int(num.replace(",", ""))), m.group(0), CONF_PATTERN / CONF_LABEL)
    if re.search(r"보험에?\s*가입(?:하였|했|되었)", text):
        emit("insurance_joined", "true", re.search(r"보험에?\s*가입\S*", text).group(0), CONF_PATTERN / CONF_LABEL)


# ---- tables --------------------------------------------------------------------------

def _col(header: list[str], *needles: str, exclude: tuple[str, ...] = ()) -> int | None:
    for i, h in enumerate(header):
        n = _norm(h)
        if any(x in n for x in needles) and not any(x in n for x in exclude):
            return i
    return None


def _table_values(rows: list[list[str]], doc_type: str, emit_row: Callable[..., None], ctx: dict[str, Any]) -> None:
    if not rows:
        return
    header = rows[0]
    # 1) label rows: first cell is a known label («참가 인원 | 120명», «대인 배상(1인당) | 1억 원»)
    for r in rows:
        if len(r) >= 2:
            g = _group_of_label(r[0])
            if g and r[1].strip():
                _apply_group(g, r[1], lambda k, v, raw, f=1.0, ocr=False, _r=r:
                             emit_row(_r, k, v, raw, CONF_TABLE_ROW * f, ocr), ctx)
    body = [r for r in rows[1:] if any(c.strip() for c in r) and [_norm(c) for c in r] != [_norm(c) for c in header]]
    # 2) staff / training tables: 성명 | 역할 | 이수 교육 (a column named 자격 is read the same way)
    name_c = _col(header, "성명", "이름")
    qual_c = _col(header, "이수교육", "자격", exclude=("번호",))
    if name_c is not None and qual_c is not None:
        staff = [r for r in body if len(r) > max(name_c, qual_c) and r[name_c].strip()]
        quals = []
        for r in staff:
            q = r[qual_c].strip()
            if q and q not in quals:
                quals.append(q)
        if staff and doc_type in ("staffing", "qualification", "plan"):
            if doc_type != "qualification":
                emit_row(None, "staff_count", str(len(staff)), f"{len(staff)}명", CONF_TABLE_HEADER)
            if quals:
                emit_row(None, "staff_qualifications", " · ".join(quals), quals[0], CONF_TABLE_HEADER)
    # 3) program tables
    prog_c = _col(header, "프로그램")
    time_c = _col(header, "시간", exclude=("소요",))
    if prog_c is not None and doc_type == "plan":
        names = [r[prog_c].strip() for r in body if len(r) > prog_c and r[prog_c].strip()]
        if names:
            emit_row(None, "program_units", str(len(names)), " · ".join(names), CONF_TABLE_HEADER)
    if prog_c is not None and time_c is not None and doc_type in ("schedule", "plan"):
        night = []
        for r in body:
            if len(r) <= max(prog_c, time_c):
                continue
            t = _TIME_RE.search(r[time_c])
            if t and int(t.group(1)) >= 20:
                night.append((r, f"{t.group(0)} {r[prog_c].strip()}"))
        if night:
            emit_row(night[0][0], "night_programs", " · ".join(n for _, n in night), night[0][0][time_c].strip(),
                     CONF_TABLE_HEADER)


# ---- sections --------------------------------------------------------------------

_SECTION_KEYS = [("setup_plan", re.compile(r"설치"))]


def _strip_bullet(text: str) -> str:
    return re.sub(r"^\s*(?:[□ㅇ○•·*▶■◦\-]|[가-하]\.|\d+[.)])\s*", "", text).strip()


_BULLET_LED = re.compile(r"^\s*[□ㅇ○•·*▶■◦\-–]")
_NUMBERED_TITLE = re.compile(r"^\s*(?:\d{1,2}|[IVX]{1,4}|[Ⅰ-Ⅻ])\s*[.)]\s*[^\s.:：]")


def layout_kind(kind: str, text: str) -> str:
    """The block kind a reader would give this block.

    PDF layout analysis labels many lines «heading»: in Korean public documents «□» is the top-level
    bullet, so «□ 참가 인원: 60명» comes back as a heading. A heading that is led by a bullet, holds a
    «label: value» pair or runs over several lines is content («paragraph»). A one-line numbered
    «list» item that reads like a title («1. 행사 개요») is a heading. Everything else is kept."""
    t = (text or "").strip()
    if kind == "heading":
        if t and ("\n" in t or _BULLET_LED.match(t) or _LABEL_COLON_RE.search(t)):
            return "paragraph"
        return kind
    if kind == "list" and t and "\n" not in t and _NUMBERED_TITLE.match(t) and len(t) <= 30 \
            and not _LABEL_COLON_RE.search(t) and not re.search(r"[.。]\s*$|다\s*$", t):
        return "heading"
    return kind


def is_section_title(b: dict[str, Any]) -> bool:
    """True when a block opens a section («5. 설치 관리», «설치 관리»), judged by `layout_kind`."""
    return b.get("kind") in ("heading", "list") and bool((b.get("text") or "").strip()) \
        and layout_kind(b["kind"], b.get("text") or "") == "heading"


# ---- document --------------------------------------------------------------------

def _snippet(text: str, raw: str, width: int = 110) -> str:
    text = text.replace("\n", " · ") if "\n" in text and " | " not in text else text
    if len(text) <= width:
        return text
    pos = max(0, text.find(raw)) if raw else 0
    start = max(0, pos - width // 3)
    return ("…" if start else "") + text[start:start + width] + ("…" if start + width < len(text) else "")


_SQUASH = re.compile(r"[\s|/·.,:()\-]")  # same as kordoc_bridge._squash: OCR lines are matched without these


def _squash_map(text: str) -> tuple[str, list[int]]:
    keep = [(i, ch) for i, ch in enumerate(text or "") if not _SQUASH.match(ch)]
    return "".join(ch for _, ch in keep), [i for i, _ in keep]


def text_ocr(b: dict[str, Any], raw: str | None = None, span: tuple[int, int] | None = None,
             unstyled: set[tuple[int, int]] | frozenset = frozenset()) -> bool:
    """Whether text of block `b` was read by OCR: the whole block (blocks.styled 0, block_style), or for a
    mostly typed block the character range `span`, or any occurrence of `raw` (compared without spaces and
    punctuation), overlapping one of the block's OCR spans. With neither given: any OCR span in the block (the
    whole block is the evidence). Positions only: the same characters elsewhere on the page do not count."""
    if b.get("styled") in (0, False) or (b.get("page"), b.get("seq")) in unstyled:
        return True
    spans = b.get("ocr_spans") or []
    if not spans:
        return False
    if span is not None:
        s, e = span
        return any(s < se and ss < e for ss, se in spans)
    if raw is None:
        return True
    needle = _SQUASH.sub("", raw)
    if not needle:
        return False
    body, index = _squash_map(b.get("text") or "")
    i = body.find(needle)
    if i < 0:  # the text cannot be placed in the block: it may lie in its OCR part
        return True
    while i >= 0:
        s, e = index[i], index[i + len(needle) - 1] + 1
        if any(s < se and ss < e for ss, se in spans):
            return True
        i = body.find(needle, i + 1)
    return False


class _Provenance:
    """Which text of a document was read by OCR (blocks.styled, block_style, blocks.ocr_spans)."""

    def __init__(self, blocks: list[dict[str, Any]], unstyled: set[tuple[int, int]]):
        self.unstyled = unstyled

    def block_ocr(self, b: dict[str, Any]) -> bool:
        return (b["page"], b["seq"]) in self.unstyled or b.get("styled") in (0, False)

    def spans(self, b: dict[str, Any]) -> list[list[int]]:
        if self.block_ocr(b):
            return [[0, len(b.get("text") or "")]]
        return [list(s) for s in (b.get("ocr_spans") or [])]

    def value_ocr(self, b: dict[str, Any], raw: str) -> bool:
        """The value's block was read by OCR, or its raw text overlaps an OCR span of the block (text_ocr)."""
        return text_ocr(b, raw or "", unstyled=self.unstyled)


_YEAR_RE = re.compile(r"(20\d{2})\s*(?:[./-]|년)\s*\d{1,2}\s*(?:[./-]|월)")


def _doc_year(blocks: list[dict[str, Any]], prov: _Provenance | None = None) -> tuple[int | None, bool]:
    """(the first year written with a month in the document, whether that text was read by OCR)."""
    for b in blocks:
        m = _YEAR_RE.search(b["text"] or "")
        if m:
            return int(m.group(1)), bool(prov and prov.value_ocr(b, m.group(0)))
    return None, False


def extract_document(doc: dict[str, Any], blocks: list[dict[str, Any]],
                     unstyled: set[tuple[int, int]] | None = None) -> list[FieldValue]:
    """Field values of one document. `blocks` are store rows (masked text)."""
    unstyled = unstyled or set()
    doc_type = doc.get("doc_type") or "other"
    prov = _Provenance(blocks, unstyled)
    year, year_ocr = _doc_year(blocks, prov)
    ctx = {"year": year, "year_ocr": year_ocr, "doc_type": doc_type}
    out: list[FieldValue] = []

    def make_emit(b: dict[str, Any], base: float, snippet_text: str | None = None, scanned: bool | None = None) -> Emit:
        """`scanned` fixes the OCR flag (section values); otherwise each value's own raw text decides, and
        `emit(..., ocr=True)` marks a value that depends on OCR text elsewhere (an inherited year)."""
        def emit(key: str, value: str, raw: str, factor: float = 1.0, ocr: bool = False) -> None:
            if key not in FIELD_KEYS:
                return
            is_ocr = scanned if scanned is not None else (ocr or prov.value_ocr(b, raw))
            if FIELD_KEYS[key][1] == "pii":
                value = pii.mask_value(value, "contact" if key.endswith("contact") else "name")
            out.append(FieldValue(
                key=key, value=value, raw=raw, doc_id=doc["id"], page=b["page"] or 1,
                snippet=_snippet(snippet_text or b["text"], raw),
                confidence=round(min(0.99, base * factor * (OCR_FACTOR if is_ocr else 1.0)), 3),
                method="rule", block_id=b["id"], doc_type=doc_type, filename=doc.get("filename"), ocr=is_ocr,
            ))
        return emit

    section: str | None = None
    section_lines: list[tuple[dict[str, Any], str]] = []

    def flush_section() -> None:
        if section and section_lines:
            b0 = section_lines[0][0]
            value = " / ".join(t for _, t in section_lines)
            # a section value joins several lines: it counts as read from a scan when any of them was
            scanned = any(prov.value_ocr(sb, t) for sb, t in section_lines)
            make_emit(b0, CONF_SECTION, scanned=scanned)(section, _clean_text(value, 160), section_lines[0][1])

    for b in blocks:
        text = b["text"] or ""
        if is_section_title(b):
            flush_section()
            section, section_lines = None, []
            for key, pat in _SECTION_KEYS:
                if pat.search(text):
                    section = key
            continue
        if section and b["kind"] in ("paragraph", "list", "heading") and text.strip():
            for ln in text.split("\n"):
                if _strip_bullet(ln):
                    section_lines.append((b, _strip_bullet(ln)))
        if b.get("table"):
            rows = b["table"]

            def emit_row(r: list[str] | None, key: str, value: str, raw: str, conf: float, ocr: bool = False,
                         _b=b) -> None:
                snip = " | ".join(c.strip() for c in r) if r else None
                # a value counted or joined over many rows (r None) is OCR when any part of the table was
                ocr = ocr or (r is None and bool(prov.spans(_b)))
                make_emit(_b, conf, snip)(key, value, raw, ocr=ocr)

            _table_values(rows, doc_type, emit_row, ctx)
            continue
        emit = make_emit(b, CONF_LABEL)
        for group, value in _label_values(text):
            _apply_group(group, value, emit, ctx)
        _pattern_values(text, emit)
    flush_section()
    return _dedupe(out)


# Keys a document states once (a section, a list, a count): the typed text gives one value per document, its most
# confident reading (the whole section rather than the label's own line, as it was at first). Every distinct SCANNED
# reading stays beside it, so a scan that contradicts the typed text survives for the scan guard
# (rules._disagreeing_scan) instead of being dropped before anything sees it. Consumers that show or pass on one
# value per document take the most confident one (judge.CaseContext.value, model_judge._field_lines).
SINGLE_PER_DOC = frozenset({"setup_plan", "night_programs", "staff_qualifications", "program_units"})


def _dedupe(values: list[FieldValue]) -> list[FieldValue]:
    """Same key + doc + value -> keep the most confident copy. A key a document states once (SINGLE_PER_DOC) keeps
    its most confident typed reading per document and every distinct scanned reading: contradictions are looked
    for before any display preference drops a scan."""
    best: dict[tuple, FieldValue] = {}
    for v in values:
        typed_once = v.key in SINGLE_PER_DOC and not v.ocr
        k = (v.key, v.doc_id, "typed") if typed_once else (v.key, v.doc_id, "value", v.value)
        cur = best.get(k)
        if cur is None or v.confidence > cur.confidence:
            best[k] = v
    return list(best.values())


def extract_case(case_id: str) -> list[FieldValue]:
    out: list[FieldValue] = []
    for d in store.list_documents(case_id):
        if not d.get("parse_ok"):
            continue
        ocr = _unstyled(d["id"])
        out.extend(extract_document(d, store.list_blocks(d["id"]), ocr))
    return out
