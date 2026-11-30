"""Automatic sorting of downloaded review material (자동 분류).

Owner: stream S1. Steps: unpack archives -> group files per application case ->
decide the document type of each file -> list missing required documents.
Rules first (file name, document title, key words on the first page); only ambiguous
files (type `other` or confidence < 0.7) go to the judgment model
(`model_judge.choose`). When no model answers, the rule result is kept.
Originals are never moved or modified; work happens on copies.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import zipfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from . import pii
from .models import DOC_TYPE_LABELS, DocType, ParsedDoc

CASE_NO_RE = re.compile(r"(?<!\d)(20\d{2}-\d{3,5})(?!\d)")

MAX_ZIP_DEPTH = 3                  # nested archives deeper than this are skipped
MAX_UNPACKED_BYTES = 2 << 30       # 2 GB per upload: guard against zip bombs
AMBIGUOUS_CONF = 0.7

# Files that are never review documents (OS litter, temp files, partial downloads).
_JUNK_NAMES = {"thumbs.db", "desktop.ini", ".ds_store"}
_JUNK_DIRS = {"__macosx", ".git", ".svn"}
_PARTIAL_EXT = {".crdownload", ".part", ".partial", ".tmp", ".download"}

# (doc type, keywords in file name or title) — order matters: more specific first. The staffing table stands
# before the training paper: a staffing table often names the training of each person («배치표(교육이수 포함)»).
_TYPE_KEYWORDS: list[tuple[DocType, tuple[str, ...]]] = [
    (DocType.STAFFING, ("배치표", "운영요원 배치", "운영요원배치", "인력 배치", "인력배치", "배치 계획", "배치계획")),
    (DocType.QUALIFICATION, ("교육이수", "이수확인", "이수 확인", "이수증")),
    (DocType.INSURANCE, ("보험", "가입증명", "가입 증명", "증권")),
    (DocType.SCHEDULE, ("일정표", "행사 일정", "행사일정", "세부 일정", "일정 계획", "일정계획")),
    (DocType.SAFETY, ("안전관리계획", "안전관리 계획", "안전계획", "안전 계획")),
    (DocType.PLAN, ("행사계획", "행사 계획", "계획서", "사업계획")),
    (DocType.APPLICATION, ("신청서", "사용신청", "사용 신청", "변경신청")),
]
# «미이수자 명단» is a list of people WITHOUT the training: the bare word does not make it the training paper.
_NOT_QUALIFICATION = ("미이수",)
# The bare word names the training paper in a FILE NAME only («이수.pdf», «이수_김가람.pdf»); inside a paper it is
# also the column «이수 교육» of a staffing table.
_NAME_ONLY: dict[DocType, tuple[str, ...]] = {DocType.QUALIFICATION: ("이수",)}
# A bracket that only names an attachment («사용신청서(행사계획서 첨부)») says nothing about the paper itself.
_ATTACH_NOTE = re.compile(r"[(\[（][^()\[\]（）]*(?:첨부|포함|별첨|붙임)[^()\[\]（）]*[)\]）]")

# Key words inside the first page (weight per hit). Used when name and title say nothing. The training paper is
# found by what only it carries (a number per training, the issuer, the confirming sentence), never by the name
# of a training: a staffing table lists a training per person and each row would count for the wrong paper.
_BODY_KEYWORDS: dict[DocType, tuple[str, ...]] = {
    DocType.QUALIFICATION: ("이수 번호", "이수번호", "발급 기관", "발급기관", "이수 확인", "이수하였음"),
    DocType.STAFFING: ("배치", "기준 인원", "명 기준", "역할", "총괄 운영요원", "운영 인력"),
    DocType.INSURANCE: ("피보험자", "보장 기간", "보험 기간", "계약자", "담보", "보장 금액", "증권번호"),
    DocType.SCHEDULE: ("1일차", "2일차", "시간 | 프로그램", "개회", "폐회"),
    DocType.SAFETY: ("비상 연락", "응급", "사고 대응", "대피", "안전 수칙"),
    DocType.PLAN: ("행사 목적", "프로그램 내용", "시설물 설치", "행사 계획", "행사 개요"),
    DocType.APPLICATION: ("신청 구분", "접수 번호", "변경 사유", "신청 기관", "제출 서류"),
}


@dataclass
class IncomingFile:
    path: Path          # working copy on disk
    rel_path: str       # path inside the upload / archive, for display
    case_hint: str = "" # case number or folder that groups this file
    folders: list[str] = field(default_factory=list)   # folder chain inside the upload (archive stems included)
    container: str = "" # name of the uploaded archive or folder this came from
    sha256: str = ""


@dataclass
class CaseGroup:
    case_no: str
    title: str
    files: list[IncomingFile] = field(default_factory=list)
    duplicates: list[dict[str, str]] = field(default_factory=list)   # skipped same-content files


# ---- unpack ------------------------------------------------------------------

def _fix_zip_name(info: zipfile.ZipInfo) -> str:
    """Korean Windows zip tools often store CP949 names without the UTF-8 flag."""
    name = info.filename
    if info.flag_bits & 0x800:
        return name
    try:
        return name.encode("cp437").decode("cp949")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return name


def is_junk(name: str) -> bool:
    """True for OS litter, Office lock files, hidden files and partial downloads."""
    base = PurePosixPath(name.replace("\\", "/")).name
    low = base.lower()
    if not base or low in _JUNK_NAMES or base.startswith(("~$", ".", "._")):
        return True
    return Path(low).suffix in _PARTIAL_EXT


def _sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _safe_parts(name: str) -> list[str]:
    parts = [p for p in name.replace("\\", "/").split("/") if p not in ("", ".", "..")]
    # drop drive letters and characters Windows cannot store
    return [re.sub(r'[<>:"|?*\x00-\x1f]', "_", p).rstrip(" .") or "_" for p in parts]


class _Budget:
    def __init__(self) -> None:
        self.left = MAX_UNPACKED_BYTES

    def take(self, n: int) -> bool:
        self.left -= n
        return self.left >= 0


def _unpack_zip(src: Path, workdir: Path, folders: list[str], container: str, rel_prefix: str,
                depth: int, budget: _Budget, out: list[IncomingFile], notes: list[dict[str, str]]) -> None:
    try:
        zf = zipfile.ZipFile(src)
    except (zipfile.BadZipFile, OSError):
        notes.append({"rel_path": rel_prefix, "reason": "압축 파일을 열지 못했습니다. 원본 파일을 다시 받아 넣으세요."})
        return
    with zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            parts = _safe_parts(_fix_zip_name(info))
            if not parts or any(p.lower() in _JUNK_DIRS for p in parts[:-1]) or is_junk(parts[-1]):
                continue
            if info.flag_bits & 0x1:
                notes.append({"rel_path": f"{rel_prefix}/{'/'.join(parts)}",
                              "reason": "암호가 걸린 파일이라 열지 못했습니다. 암호를 풀어 다시 넣으세요."})
                continue
            if not budget.take(info.file_size):
                notes.append({"rel_path": rel_prefix, "reason": "압축을 푼 크기가 너무 큽니다. 나누어 넣으세요."})
                return
            dst = workdir.joinpath(*parts)
            dst.parent.mkdir(parents=True, exist_ok=True)
            try:
                with zf.open(info) as fsrc, open(dst, "wb") as fdst:
                    shutil.copyfileobj(fsrc, fdst)
            except (zipfile.BadZipFile, OSError, RuntimeError):
                notes.append({"rel_path": f"{rel_prefix}/{'/'.join(parts)}",
                              "reason": "압축 안의 파일을 꺼내지 못했습니다. 원본 파일을 다시 받아 넣으세요."})
                continue
            rel = f"{rel_prefix}/{'/'.join(parts)}"
            chain = folders + parts[:-1]
            if dst.suffix.lower() == ".zip":
                if depth >= MAX_ZIP_DEPTH:
                    notes.append({"rel_path": rel, "reason": "압축이 너무 여러 겹입니다. 한 번 풀어서 넣으세요."})
                    continue
                inner = dst.parent / (dst.stem + "_unzipped")
                _unpack_zip(dst, inner, chain + [dst.stem], container, rel, depth + 1, budget, out, notes)
                continue
            out.append(IncomingFile(path=dst, rel_path=rel, case_hint=_hint(chain, container), folders=chain,
                                    container=container))


def _hint(folders: list[str], container: str) -> str:
    """Display hint kept for compatibility: the nearest folder with a case number, else the top folder."""
    for f in reversed(folders):
        if CASE_NO_RE.search(f):
            return f
    return folders[0] if folders else container


def unpack(paths: list[Path], workdir: Path, notes: list[dict[str, str]] | None = None) -> list[IncomingFile]:
    """Copy inputs into workdir, expanding .zip archives (nested up to MAX_ZIP_DEPTH) and
    folders. Junk files are skipped. `notes` collects files that could not be read."""
    workdir.mkdir(parents=True, exist_ok=True)
    notes = notes if notes is not None else []
    budget = _Budget()
    out: list[IncomingFile] = []
    used: set[str] = set()

    def slot(name: str) -> Path:
        base, n = name, 1
        while base.lower() in used:
            n += 1
            base = f"{Path(name).stem}_{n}{Path(name).suffix}"
        used.add(base.lower())
        return workdir / base

    for src in paths:
        src = Path(src)
        if src.is_dir():
            root = slot(src.name)
            for f in sorted(src.rglob("*")):
                if not f.is_file():
                    continue
                rel_parts = list(f.relative_to(src).parts)
                if any(p.lower() in _JUNK_DIRS for p in rel_parts[:-1]) or is_junk(f.name):
                    continue
                dst = root.joinpath(*rel_parts)
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(f, dst)
                chain = [src.name] + rel_parts[:-1]
                rel = "/".join([src.name] + rel_parts)
                if dst.suffix.lower() == ".zip":
                    _unpack_zip(dst, dst.parent / (dst.stem + "_unzipped"), chain + [dst.stem], src.name, rel, 1,
                                budget, out, notes)
                    continue
                out.append(IncomingFile(path=dst, rel_path=rel, case_hint=_hint(chain, src.name), folders=chain,
                                        container=src.name))
        elif src.suffix.lower() == ".zip":
            _unpack_zip(src, slot(src.stem), [], src.stem, src.name, 1, budget, out, notes)
        else:
            if is_junk(src.name):
                continue
            dst = slot(src.name)
            if dst.resolve() != src.resolve():
                shutil.copyfile(src, dst)
            out.append(IncomingFile(path=dst, rel_path=src.name, case_hint="", folders=[], container=""))
    for f in out:
        f.sha256 = _sha256(f.path)
    return out


# ---- grouping ----------------------------------------------------------------

def _case_no_of(f: IncomingFile) -> str | None:
    """Case number from the nearest folder, then the file name, then the archive name."""
    for name in [*reversed(f.folders), f.path.name, f.container]:
        m = CASE_NO_RE.search(name or "")
        if m:
            return m.group(1)
    return None


def clean_title(name: str) -> str:
    """«보완_2026-0731_한마음가을축제» -> «한마음가을축제»; «제출서류_2026-0731» -> «제출서류»."""
    t = CASE_NO_RE.sub(" ", Path(name).stem if Path(name).suffix.lower() == ".zip" else name)
    t = re.sub(r"^(?:추가제출|보완자료|보완|제출서류)(?=[_\s-])", " ", t.strip(" _-"))
    t = re.sub(r"[_\s-]+", " ", t).strip()
    return t or name


def _strip_wrapper(files: list[IncomingFile]) -> int:
    """Number of leading folders shared by every file (a single wrapper folder is not a case)."""
    chains = [f.folders for f in files]
    if not chains:
        return 0
    n = 0
    while all(len(c) > n + 1 for c in chains) and len({c[n] for c in chains}) == 1:
        n += 1
    return n


def group_cases(files: list[IncomingFile], source_name: str) -> list[CaseGroup]:
    """Group files per case: case-number pattern in folder or file names first, then the
    top folder (after peeling a shared wrapper folder), else one case for the whole upload.
    Files with the same content inside one case are kept once (the rest are listed in
    `duplicates`)."""
    keyed: dict[str, list[IncomingFile]] = {}
    titles: dict[str, str] = {}
    numbered = {id(f): _case_no_of(f) for f in files}

    # top folder of each numbered case -> its case number, so loose files in that folder join it
    folder_case: dict[tuple[str, str], str] = {}
    for f in files:
        no = numbered[id(f)]
        if no and f.folders:
            folder_case.setdefault((f.container, f.folders[0]), no)

    loose_by_container: dict[str, list[IncomingFile]] = {}
    for f in files:
        no = numbered[id(f)]
        if no:
            folder = next((x for x in reversed(f.folders) if no in x), "") or f.container or source_name
            titles.setdefault(no, clean_title(folder))
            keyed.setdefault(no, []).append(f)
        elif f.folders and (f.container, f.folders[0]) in folder_case:
            keyed.setdefault(folder_case[(f.container, f.folders[0])], []).append(f)
        else:
            loose_by_container.setdefault(f.container, []).append(f)

    for cont, fs in loose_by_container.items():
        skip = _strip_wrapper(fs)
        tops = {f.folders[skip] if len(f.folders) > skip else None for f in fs}
        if len(tops) >= 2 and None not in tops:   # several case folders side by side
            for f in fs:
                key = f"folder:{cont}/{f.folders[skip]}"
                titles.setdefault(key, clean_title(f.folders[skip]))
                keyed.setdefault(key, []).append(f)
        else:                                     # everything else is one case
            key = f"upload:{cont}"
            only = next(iter(tops)) if len(tops) == 1 else None
            titles.setdefault(key, clean_title(only or cont or source_name))
            keyed.setdefault(key, []).extend(fs)

    groups: list[CaseGroup] = []
    for key, fs in keyed.items():
        g = CaseGroup(case_no=key if CASE_NO_RE.fullmatch(key) else "", title=titles.get(key) or clean_title(source_name))
        seen: dict[str, IncomingFile] = {}
        for f in fs:
            first = seen.get(f.sha256) if f.sha256 else None
            if first is not None:
                g.duplicates.append({"rel_path": f.rel_path, "same_as": first.rel_path, "sha256": f.sha256})
                continue
            if f.sha256:
                seen[f.sha256] = f
            g.files.append(f)
        groups.append(g)
    return groups


# ---- document type -----------------------------------------------------------

def _keyword_type(text: str, name: bool = False) -> DocType | None:
    main = _ATTACH_NOTE.sub(" ", text)
    for cand in ((main, text) if main.strip() and main != text else (text,)):
        for dt, kws in _TYPE_KEYWORDS:
            if dt == DocType.QUALIFICATION and any(n in cand for n in _NOT_QUALIFICATION):
                continue
            if any(k in cand for k in (kws + _NAME_ONLY.get(dt, ()) if name else kws)):
                return dt
    return None


def _body_scores(text: str) -> dict[DocType, int]:
    return {dt: sum(text.count(k) for k in kws) for dt, kws in _BODY_KEYWORDS.items()}


def rule_type(filename: str, parsed: ParsedDoc | None) -> tuple[DocType, float, str]:
    """Rules only: file name -> document title -> key words on the first page."""
    stem = Path(filename).stem
    dt = _keyword_type(stem, name=True)
    if dt:
        return dt, 0.95, "rule"
    if parsed and parsed.ok and parsed.blocks:
        first_page = min(b.page for b in parsed.blocks)
        page_blocks = [b for b in parsed.blocks if b.page == first_page]
        titles = [b.text for b in page_blocks if b.kind == "heading"][:2] or [page_blocks[0].text]
        dt = _keyword_type(" ".join(titles)[:200])
        if dt:
            return dt, 0.85, "rule"
        head = " ".join(b.text for b in parsed.blocks[:3])
        dt = _keyword_type(head[:300])
        if dt:
            return dt, 0.8, "rule"
        scores = _body_scores("\n".join(b.text for b in page_blocks))
        ranked = sorted(scores.items(), key=lambda kv: -kv[1])
        best, best_n = ranked[0]
        second_n = ranked[1][1] if len(ranked) > 1 else 0
        if best_n >= 2 and best_n > second_n:
            return best, 0.75 if best_n - second_n >= 2 else 0.6, "rule"
        if best_n >= 1 and best_n > second_n:
            return best, 0.5, "rule"
    return DocType.OTHER, 0.3, "rule"


def _ask_model(filename: str, parsed: ParsedDoc | None) -> tuple[DocType, float] | None:
    from . import model_judge  # local import: S2a owns the model

    labels = [DOC_TYPE_LABELS[d] for d in DocType]
    evidence = [f"파일 이름: {filename}"]
    if parsed and parsed.ok:
        evidence.append(" ".join(b.text for b in parsed.blocks[:8])[:800])
    try:
        label, probs = model_judge.choose("이 문서는 어떤 제출 서류인가?", labels, evidence)
    except Exception:  # noqa: BLE001 - a model failure must never stop classification
        return None
    if not label or label not in labels:
        return None
    dt = list(DocType)[labels.index(label)]
    return dt, float((probs or {}).get(label, AMBIGUOUS_CONF))


def classify_document(filename: str, parsed: ParsedDoc | None) -> tuple[DocType, float, str]:
    """Return (doc type, confidence, method). Rules first; ambiguous files go to the model."""
    dt, conf, method = rule_type(filename, parsed)
    if dt == DocType.OTHER or conf < AMBIGUOUS_CONF:
        answer = _ask_model(filename, parsed)
        if answer is not None:
            return answer[0], round(answer[1], 3), "model"
    return dt, conf, method


def missing_docs(present: set[str], required: list[str], doc_names: dict[str, Any] | None = None,
                 docs: list[dict[str, Any]] | None = None) -> list[str]:
    """Required document types not submitted. With a criteria pack the table may also name papers that
    are none of the built-in types (`doc_names: {key: {label, keywords}}`; the caller passes the ones the table asks
    for, checks.required_names): such a key counts as submitted when a current document matches it by file name or
    first-page title (`docs`: [{filename, title}], `name_match`). Without `doc_names` this is the behaviour without one
    exactly."""
    names = doc_names or {}
    found = named_present(names, docs or []) if names else set()
    out = [r for r in required if r not in present and r not in found]
    out += [k for k in names if k not in found and k not in out and k not in present]
    return out


# ---- papers a criteria pack names that are none of the built-in types --------------------------------

def _flat(s: str) -> str:
    return re.sub(r"\s+", "", s or "").lower()


def name_keywords(entry: dict[str, Any] | None) -> list[str]:
    """The words a named paper is found by: its keywords, else its label."""
    entry = entry or {}
    words = [str(k) for k in entry.get("keywords") or [] if str(k).strip()]
    return words or ([str(entry["label"])] if str(entry.get("label") or "").strip() else [])


def doc_title(blocks: list[dict[str, Any]]) -> tuple[str, dict[str, Any] | None]:
    """(title, block) of a document's first page: its first heading, else its first text line (at most 80
    characters). Blocks are the stored ones (masked text)."""
    if not blocks:
        return "", None
    first = min(int(b.get("page") or 1) for b in blocks)
    page = [b for b in blocks if int(b.get("page") or 1) == first and (b.get("text") or "").strip()
            and b.get("kind") != "image"]
    b = next((x for x in page if x.get("kind") == "heading"), None) or (page[0] if page else None)
    if b is None:
        return "", None
    return (b.get("text") or "").strip().split("\n")[0].strip()[:80], b


def name_match(entry: dict[str, Any] | None, filename: str, title: str) -> str | None:
    """How a document is the named paper `entry`: «file» (a keyword in its file name), «title» (in its
    first-page title), or None. Spacing and letter case do not matter."""
    words = [_flat(w) for w in name_keywords(entry)]
    words = [w for w in words if w]
    if not words:
        return None
    if any(w in _flat(Path(filename or "").stem) for w in words):
        return "file"
    if any(w in _flat(title) for w in words):
        return "title"
    return None


def named_present(doc_names: dict[str, Any], docs: list[dict[str, Any]]) -> set[str]:
    """The keys of `doc_names` some document matches (docs: [{filename, title}])."""
    return {k for k, entry in (doc_names or {}).items()
            if any(name_match(entry if isinstance(entry, dict) else {}, d.get("filename") or "", d.get("title") or "")
                   for d in docs)}


# ---- several documents in one file (merged PDF) ---------------------------------------

# A section heading («4. 운영요원 배치», «□ 보험 가입», «가. 일정») is not a document title.
_SECTION_LED = re.compile(r"^\s*(?:[□ㅇ○•·*▶■◦\-–]|\d{1,2}\s*[.)]|[IVX]{1,4}\s*[.)]|[Ⅰ-Ⅻ]|[가-하]\s*[.)])")
# Document titles end like «…신청서», «…일정표», «…가입증명서», «…확인서», optionally «(2쪽)».
_TITLE_END = re.compile(r"(?:서|표|증명|증빙|사본)\s*(?:\([^)]*\))?$")


def page_titles(parsed: ParsedDoc) -> list[tuple[int, DocType, str]]:
    """(page, document type, title) for every page that opens with a document title such as «행사계획서» or
    «배상책임보험 가입증명서» (its first text line, short, not a section heading or a «label: value» line)."""
    out: list[tuple[int, DocType, str]] = []
    if not parsed or not parsed.ok:
        return out
    for page in sorted({b.page for b in parsed.blocks}):
        first = next((b for b in parsed.blocks if b.page == page and b.kind not in ("image", "table")
                      and (b.text or "").strip()), None)
        if first is None:
            continue
        title = first.text.strip().split("\n")[0].strip()
        if len(title) > 40 or ":" in title or "：" in title or _SECTION_LED.match(title) or not _TITLE_END.search(title):
            continue
        dt = _keyword_type(title)
        if dt is not None:
            out.append((page, dt, title))
    return out


# A 행사계획서 normally holds its own schedule and safety sections. A later page titled «세부 일정표» or
# «안전관리 계획서» is such a section, not another submitted document; only the schedule's own title
# («행사일정표») or an attachment mark («붙임», «별첨», «별지», «첨부») starts one.
_SECTIONS_OF: dict[DocType, dict[DocType, tuple[str, ...]]] = {
    DocType.PLAN: {DocType.SCHEDULE: ("행사일정표",), DocType.SAFETY: ()},
}
_ATTACHMENT = re.compile(r"^(?:붙임|별첨|별지|첨부)")


def _is_section(current: DocType | None, dt: DocType, title: str) -> bool:
    own = _SECTIONS_OF.get(current, {}) if current is not None else {}
    if dt not in own:
        return False
    t = re.sub(r"\s+", "", title)
    if _ATTACHMENT.match(t):
        return False
    t = re.sub(r"\([^)]*\)$", "", t)
    return not any(t.endswith(name) for name in own[dt])


def document_parts(parsed: ParsedDoc) -> list[dict[str, object]]:
    """Where a file holds several submitted documents (a merged PDF): one entry per page on which a new document
    type starts, [{page, doc_type, label, title}]. Empty when the file is one document. Titles are masked
    (pii.mask) like every other stored text."""
    parts: list[dict[str, object]] = []
    current: DocType | None = None
    for page, dt, title in page_titles(parsed):
        if dt == current or _is_section(current, dt, title):
            continue
        current = dt
        parts.append({"page": page, "doc_type": dt.value, "label": DOC_TYPE_LABELS[dt], "title": pii.mask(title)[0]})
    if len({p["doc_type"] for p in parts}) < 2:
        return []
    return parts


def merged_parts(docs: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Document type -> the first merged file (and page) that seems to hold it: {filename, page, doc_id}."""
    out: dict[str, dict[str, Any]] = {}
    for d in docs:
        for p in json.loads(d.get("parts_json") or "[]"):
            if p["doc_type"] != d.get("doc_type"):
                out.setdefault(p["doc_type"], {"filename": d["filename"], "page": p["page"], "doc_id": d["id"]})
    return out
