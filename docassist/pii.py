"""Personal data masking applied BEFORE text is stored, indexed or shown.

Owner: stream S1. Masks phone numbers, resident registration numbers, e-mail addresses
and person names that stand next to a role word (현장 책임자 김민준 -> 현장 책임자 김●●).
Counts such as «120명» are kept. Originals are never modified; only stored text is masked.

Name masking is deliberately conservative: a name must start with a common Korean
surname and must sit right after a role word (with or without a colon / table cell
separator) or right before a role suffix (김민준 대표). Staff names in staffing
tables are not masked because reviewers match them against the training papers.
"""

from __future__ import annotations

import re

MASK = "●"

_PATTERNS = [
    ("rrn", re.compile(r"\b\d{6}\s*-\s*[1-8]\d{6}\b")),
    ("phone", re.compile(r"\b01[016789]\s*-?\s*\d{3,4}\s*-?\s*\d{4}\b")),
    ("tel", re.compile(r"\b0\d{1,2}\s*-\s*\d{3,4}\s*-\s*\d{4}\b")),
    ("email", re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")),
]

# Role words after which a person's name is expected (longest first when matched).
ROLE_WORDS = [
    "현장 책임자", "현장책임자", "현장 담당", "담당자", "보호자", "신청인", "신청자", "작성자", "대표자", "책임자",
    "연락 담당", "연락담당", "구청장",
]
# Role words after a name (김민준 대표, 김민준 주무관).
ROLE_SUFFIXES = ["주무관", "대표", "보호자", "팀장"]

_COMPOUND_SURNAMES = ["남궁", "제갈", "선우", "황보", "독고", "사공", "서문", "동방"]
_SURNAMES = set(
    "김이박최정강조윤장임한오서신권황안송류유전홍고문양손배백허남심노하곽성차주우구민진나지엄원채천방공현"
    "함변염여추도소석선설마길연위표명기반왕금옥육인맹제모탁국어은편용예경봉사부가복태목형피두감음빈동온호범"
    "좌팽승간상시갈단견당화창옹순빙종풍"
)
# Words that look like «surname + syllables» but are common nouns in these documents.
_STOPWORDS = {
    "배치표", "배정표", "연락처", "연락망", "명단표", "서명란", "확인서", "동의서", "신청서", "계획서", "운영요원",
    "참가자", "운영자", "관리자", "보호자", "담당자", "책임자", "신청자", "안전요원", "주무관", "구청장", "일반단체",
    "야외형", "실내형", "거리형", "체험형", "시민회", "주민회", "위원회", "봉사회", "상인회",
    "미정", "없음", "추후", "지정", "배치", "협의", "승인", "연락", "확인", "동의", "참여", "참가", "배정",
    "서명", "명단", "대표", "시민", "팀장", "전원", "공동", "기관", "구청", "공단", "포함", "예정", "별도", "변경",
    "이송", "안전", "주관", "현장", "진행", "문의", "방문", "동행", "상주", "인원", "정보", "성명",
    # names of a training or of a task, written where a name could stand («현장 책임자 | 안전관리 교육 이수»)
    "안전관리", "안전교육", "심폐소생", "소방안전", "인명구조", "안내", "경비", "주차", "전기", "시설", "음향", "조명",
    "기획", "홍보", "구조", "구급", "방역", "위생", "공연", "전시", "허가", "조합원", "주민", "지역",
}
# An act word with an ending is not a name: «구청장 승인서 첨부», «구청장 승인함», «구청장 허가서 사본».
_ACT_STEMS = ("승인", "허가", "동의")
_ACT_TAILS = set("서함을를은는이가도후전시중건란")
# The word in front of a suffix role is a unit of an organisation, not a person: «안전팀 팀장», «시설팀 주무관».
_UNIT_TAILS = set("팀과부국처")
# After «… 대표», «… 팀장», «… 주무관» these words still belong to a person («김민준 대표 연락처»).
_PERSON_FOLLOW = ("연락처", "전화", "휴대", "서명", "성명", "직인", "날인", "이름")

_HANGUL = "가-힣"


def _blank(m: re.Match) -> str:
    return "".join(MASK if ch.isalnum() else ch for ch in m.group(0))


def _surname_len(name: str) -> int:
    """Length of the surname prefix (1 or 2), or 0 when the word does not start with one."""
    if name[:2] in _COMPOUND_SURNAMES and len(name) >= 3:
        return 2
    return 1 if name[:1] in _SURNAMES else 0


def is_probable_name(word: str, strict: bool) -> bool:
    """strict=True (no separator after the role word): exactly surname + 2 syllables."""
    if not re.fullmatch(f"[{_HANGUL}]{{2,4}}", word) or word in _STOPWORDS:
        return False
    if len(word) == 3 and word[:2] in _ACT_STEMS and word[2] in _ACT_TAILS:
        return False
    sl = _surname_len(word)
    if not sl:
        return False
    if strict:
        return len(word) == sl + 2
    return 2 <= len(word) <= sl + 3


def mask_name(name: str) -> str:
    """김민준 -> 김●●, 남궁민수 -> 남궁●●."""
    sl = _surname_len(name) or 1
    return name[:sl] + MASK * (len(name) - sl)


def _role_alt() -> str:
    words = sorted(ROLE_WORDS, key=len, reverse=True)
    return "|".join(w.replace(" ", r"\s*") for w in words)


_ROLE_RE = re.compile(
    rf"(?P<role>{_role_alt()})(?P<sep>\s*[:：|]\s*|\s+)(?P<names>[{_HANGUL}]{{2,4}}(?:\s*[,·/]\s*[{_HANGUL}]{{2,4}})*)"
    rf"(?![{_HANGUL}])"
)
_SUFFIX_RE = re.compile(
    rf"(?<![{_HANGUL}])(?P<name>[{_HANGUL}]{{3,4}})\s?(?P<suffix>{'|'.join(ROLE_SUFFIXES)})"
)
_NAME_SPLIT_RE = re.compile(r"(\s*[,·/]\s*)")


def _suffix_is_no_title(name: str, suffix: str, after: str) -> bool:
    """Whether «<word> <suffix role>» is ordinary wording and not a person with a title.

    The suffix roles are also everyday words: «우리 마을의 대표 축제», «가상시 대표 음악회», «조합원 대표 인사»,
    «안전팀 팀장 1명 배치», «시설팀 주무관 통보». Three signs, each enough:
    the word in front ends like a unit of an organisation; the role is counted («팀장 1명»); or «대표» is used as
    «representative …» in front of another noun. A person's line («김민준 대표», «김민준 대표 연락처», «김민준
    대표가») shows none of them. The price: «김민준 대표 인사말» keeps the name; the contact patterns still apply."""
    if name[-1] in _UNIT_TAILS:
        return True
    if re.match(r"\s*\d+\s*(?:명|인)(?![가-힣])", after):
        return True
    if suffix == "대표":
        nxt = re.match(rf"[ \t]+([{_HANGUL}]{{2,}})", after)
        if nxt and not nxt.group(1).startswith(_PERSON_FOLLOW):
            return True
    return False


def _mask_role_names(text: str) -> tuple[str, int]:
    count = 0

    def repl(m: re.Match) -> str:
        nonlocal count
        strict = not re.search(r"[:：|]", m.group("sep"))
        parts = _NAME_SPLIT_RE.split(m.group("names"))
        out = []
        for i, part in enumerate(parts):
            if i % 2 == 1:  # separator
                out.append(part)
                continue
            if is_probable_name(part, strict):
                out.append(mask_name(part))
                count += 1
            else:
                # stop at the first word that is not a name (rest of the sentence)
                out.append("".join(parts[i:]))
                break
            if strict:  # without a separator only one name is taken
                out.append("".join(parts[i + 1:]))
                break
        return m.group("role") + m.group("sep") + "".join(out)

    text = _ROLE_RE.sub(repl, text)

    def repl_suffix(m: re.Match) -> str:
        nonlocal count
        name = m.group("name")
        if not is_probable_name(name, strict=True) or _suffix_is_no_title(name, m.group("suffix"), m.string[m.end():]):
            return m.group(0)
        count += 1
        return mask_name(name) + m.group(0)[len(name):]

    text = _SUFFIX_RE.sub(repl_suffix, text)
    return text, count


def _looks_like_pipe_table(text: str) -> bool:
    lines = text.split("\n")
    return len(lines) >= 2 and all(" | " in ln or ln.strip() == "" for ln in lines)


def _mask_plain(text: str) -> tuple[str, int]:
    count = 0
    for _, pat in _PATTERNS:
        text, n = pat.subn(_blank, text)
        count += n
    text, n = _mask_role_names(text)
    return text, count + n


def _norm_label(cell: str) -> str:
    return re.sub(r"[\s:：□ㅇ○•·\-*]", "", cell or "")


_ROLE_NORMS = {w.replace(" ", "") for w in ROLE_WORDS}


def _is_role_cell(cell: str) -> bool:
    n = _norm_label(cell)
    return n in _ROLE_NORMS or any(n.startswith(r) and n.endswith(("명", "성명")) for r in _ROLE_NORMS)


def _mask_name_cell(cell: str) -> tuple[str, int]:
    """Mask a table cell that holds only names (role column or role label row)."""
    count = 0
    pieces = _NAME_SPLIT_RE.split(cell.strip())
    out = []
    for i, p in enumerate(pieces):
        if i % 2 == 0:
            head = re.match(rf"[{_HANGUL}]{{2,4}}", p)
            # a cell that goes on with more words («안전관리 교육 이수») is a description, not a name; a title
            # after the name («김민준 주무관») or a bracket, a number, an honorific may follow
            tail = p[head.end():].strip() if head else ""
            if head and re.match(rf"[{_HANGUL}]", tail) and not tail.startswith((*ROLE_SUFFIXES, "님", "외", "씨")):
                second = re.match(rf"[{_HANGUL}]{{2,4}}(?![{_HANGUL}])", tail)
                if not (second and is_probable_name(second.group(0), strict=True)):   # «김민준 박지우»
                    head = None
            if head and is_probable_name(head.group(0), strict=False):
                p = mask_name(head.group(0)) + p[head.end():]
                count += 1
        out.append(p)
    return "".join(out), count


def mask_table(rows: list[list[str]]) -> list[list[str]]:
    """Mask table cells. A cell is also masked as a name when its row label (left cell)
    or its column header is a role word, so «현장 책임자 | 김민준» never leaks."""
    return _mask_table(rows)[0]


def _mask_table(rows: list[list[str]]) -> tuple[list[list[str]], int]:
    total = 0
    header = rows[0] if rows else []
    role_cols = {i for i, c in enumerate(header) if _is_role_cell(c)}
    out: list[list[str]] = []
    for r_i, row in enumerate(rows):
        new_row = []
        for c_i, cell in enumerate(row):
            text, n = _mask_plain(cell or "")
            total += n
            by_row = c_i > 0 and _is_role_cell(row[c_i - 1] or "")
            by_col = r_i > 0 and c_i in role_cols
            if (by_row or by_col) and MASK not in text:
                text, n = _mask_name_cell(text)
                total += n
            new_row.append(text)
        out.append(new_row)
    return out, total


def mask(text: str) -> tuple[str, int]:
    """Return (masked text, number of masked spans).

    Table text produced by the document bridge («a | b» lines) is masked cell by cell
    with the same logic as `mask_table`, so block text and table cells always agree."""
    if not text:
        return text, 0
    if _looks_like_pipe_table(text):
        rows = [ln.split(" | ") for ln in text.split("\n")]
        masked, n = _mask_table(rows)
        return "\n".join(" | ".join(r) for r in masked), n
    return _mask_plain(text)


def mask_contacts(text: str) -> tuple[str, int]:
    """Only the pattern-based personal data (resident numbers, phone numbers, e-mail addresses), not names next to
    role words: for the text of standards documents (criteria_pack), where «구청장 승인» is a rule and
    not a person, while a contact number in a standards document is still masked before it is stored."""
    count = 0
    for _, pat in _PATTERNS:
        text, n = pat.subn(_blank, text or "")
        count += n
    return text, count


def mask_value(value: str, kind: str = "name") -> str:
    """Safety net for personal field values: always return a masked form."""
    if not value:
        return value
    if kind == "contact":
        return re.sub(r"\d", MASK, value)
    if MASK in value:
        return value
    m = re.fullmatch(rf"[{_HANGUL}]{{2,5}}", value.strip())
    if m:
        return mask_name(value.strip())
    masked, _ = mask(value)
    return masked
