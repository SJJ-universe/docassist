"""Build the FICTIONAL evaluation set: 20 review cases in 19 zip bundles plus their answers (gold.json).

Everything here is invented (가상 사례): organisations are named «가상…», people are placeholder names,
phone numbers use the 010-0000 test pattern. Case numbers 2026-7001..2026-7020 are a fictional range
reserved for evaluation (the case-number pattern of the app is «yyyy-nnnn»).

The gold file is the case SPECIFICATION: what each bundle was built to contain and what a careful
reader should conclude for every check item under the built-in example table
(docassist/criteria/example_event_v0.yaml). It is written by hand in CASES below and is never
derived from running the pipeline. The key states what the standard means, not what the code does.

What the cases vary (each inserted error appears at least once; some cases combine two):
  - complete, consistent cases (7001-7003)
  - each required paper missing once (7004-7009)
  - staff: head count against the basis of the staffing table (7010), too few staff for 1 per 50 (7011)
  - insurance: starts after the event (7012), ends before it (7013), limit below 1억 원 (7008, 7013, 7014)
  - schedule one day short of the plan (7015), no safety staff (7016), no setup plan (7017),
    no 구청 협의 (7018), head count above the capacity of 300 and a members-only target group (7019)
  - evening programme: its safety plan as text (C-05 met), as a scanned table (C-05 held), none (해당 없음)
  - a vague safety plan (C-04 보완 필요, a model item)
  - formats: HWPX (kordoc generate), text PDF (1 or 2 pages, «□» bullets), PDF with a scanned table image
  - file-name noise (scan_001.pdf, 첨부3.hwpx), nested folders, files at the zip root, two cases in one
    zip, a duplicate file, an OS junk file, CP949-encoded zip entry names without the UTF-8 flag,
    label synonyms, three date styles, three money notations

    python -m samples.make_eval_set            # writes samples/out/eval/*.zip and gold.json
"""

from __future__ import annotations

import json
import math
import shutil
import sys
import zipfile
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

import fitz  # PyMuPDF: samples only (AGPL), never bundled into the product

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "out" / "eval"
sys.path.insert(0, str(ROOT.parent))

from docassist import kordoc_bridge  # noqa: E402
from samples.make_samples import FONT, Pdf  # noqa: E402

SET_ID = "docassist-eval-fictional-v1"
CRITERIA = {"id": "example_event", "version": "0.5"}
ITEMS = ["A-01", "A-02", "A-03", "A-04", "B-01", "B-02", "B-03", "C-01", "C-02", "C-03", "C-04", "C-05",
         "D-01", "D-02"]
MODEL_ITEMS = {"A-01", "C-04", "C-05"}
REQUIRED = ["application", "plan", "schedule", "staffing", "qualification", "insurance"]
ZIP_TIME = (2026, 10, 1, 9, 0, 0)

# numbers of the example standard (the key is derived from the Spec literals with these)
CAPACITY = 300
PER_STAFF = 50
MIN_LIMIT = 100_000_000
EVENT_TYPE = "일반단체 · 야외형"

STAFF_POOL = [
    ("최하늘", "응급처치 교육 이수"), ("정가람", "안전관리 교육 이수"), ("한별", "안전관리 교육 이수"),
    ("윤보라", "행사 안전 교육 이수"), ("오성운", "안전관리 교육 이수"), ("강바다", "응급처치 교육 이수"),
    ("서파도", "행사 안전 교육 이수"), ("임솔", "안전관리 교육 이수"), ("문가람", "응급처치 교육 이수"),
]
MANAGERS = ["이서연", "박도윤", "김하은", "정시우", "최지안", "강예준", "조수아", "윤서진", "장하린", "임도하"]
VENUES = ["가상시 중앙공원 잔디광장", "가상시 강변광장", "가상시 문화회관 앞마당"]


# ---------------------------------------------------------------------------
# case specification
# ---------------------------------------------------------------------------

@dataclass
class Spec:
    no: str
    title: str
    org: str
    event: str
    target: str
    participants: int
    start: date
    days: int                                     # number of event days (2 or 3)
    programs: list[tuple[str, str, str]]          # daytime units: (name, content, hours)
    staff: int
    safety_staff: int = 1
    goals: tuple[str, ...] = ()
    venue: str | None = None                      # default: one of VENUES by case number
    basis: int | None = None                      # staffing table «N명 기준»; default = participants
    sched_days: int | None = None                 # days covered by the schedule; default = days
    ins_start: date | None = None                 # default: start - 20 days
    ins_end: date | None = None                   # default: end + 20 days
    person_limit: str = "1억 원"
    setup: bool = True
    safety: str = "concrete"                      # concrete | vague
    manager: bool = True
    consult: bool = True
    night: str | None = None                      # None | text | scan
    date_style: str = "dot"                       # dot | iso | korean
    formats: dict[str, str] = field(default_factory=dict)    # doc type -> hwpx | pdf | pdf2 | scan
    names: dict[str, str] = field(default_factory=dict)      # doc type -> file name
    titles: dict[str, str] = field(default_factory=dict)     # doc type -> document title
    omit: tuple[str, ...] = ()
    extras: tuple[str, ...] = ()                  # brochure | safety_doc
    layout: str = "folder"                        # folder | root | nested | wrapped
    duplicate: str | None = None                  # doc type copied under a second name
    junk: bool = False
    bundle: str | None = None                     # zip shared with another case
    cp949: bool = False
    labels: dict[str, str] = field(default_factory=dict)     # label wording variants in plan/application
    defects: tuple[str, ...] = ("complete",)
    expect: dict[str, tuple[str, str]] = field(default_factory=dict)   # item -> (verdict, reason tag)
    note: str = ""

    @property
    def end(self) -> date:
        return self.start + timedelta(days=self.days - 1)

    @property
    def folder(self) -> str:
        return f"{self.no}_{self.title}"

    @property
    def place(self) -> str:
        return self.venue or VENUES[int(self.no[-2:]) % len(VENUES)]

    @property
    def manager_name(self) -> str:
        return MANAGERS[int(self.no[-2:]) % len(MANAGERS)]

    @property
    def phone(self) -> str:
        return f"010-0000-{1000 + int(self.no[-2:]) * 7:04d}"

    def fmt(self, doc_type: str) -> str:
        default = {"application": "hwpx", "plan": "hwpx", "safety": "hwpx"}.get(doc_type, "pdf")
        return self.formats.get(doc_type, default)

    def name(self, doc_type: str) -> str:
        ext = {"hwpx": ".hwpx"}.get(self.fmt(doc_type), ".pdf")
        default = {
            "application": "사용신청서", "plan": "행사계획서", "schedule": "행사일정표", "staffing": "운영요원배치표",
            "qualification": "교육이수확인서", "insurance": "보험가입증명서", "safety": "안전관리계획서",
            "brochure": "단체소개",
        }[doc_type]
        return self.names.get(doc_type, default + ext)

    def title_of(self, doc_type: str, default: str) -> str:
        return self.titles.get(doc_type, default)

    def label(self, word: str) -> str:
        """Label wording used by this applicant («참가 인원» or «참여 인원», «행사 기간» or «운영 기간»)."""
        return self.labels.get(word, word)

    def staff_rows(self) -> list[tuple[str, str, str]]:
        k = int(self.no[-2:])
        rows = []
        for i in range(self.staff):
            name, course = STAFF_POOL[(k + i) % len(STAFF_POOL)]
            role = "총괄 운영요원" if i == 0 else "프로그램 운영요원" if i < 3 else "안내 운영요원"
            rows.append((name, role, course))
        return rows


def night_program() -> tuple[str, str, str]:
    return ("불빛 공연", "야간 조명 공연과 마을 합창", "1시간")


# ---------------------------------------------------------------------------
# text helpers
# ---------------------------------------------------------------------------

def _dot(d: date, year: bool = True) -> str:
    return f"{d.year}. {d.month}. {d.day}." if year else f"{d.month}. {d.day}."


def date_range(a: date, b: date, style: str) -> str:
    if style == "iso":
        return f"{a.isoformat()} ~ {b.isoformat()}"
    if style == "korean":
        tail = f"{b.year}년 {b.month}월 {b.day}일" if b.year != a.year else f"{b.month}월 {b.day}일"
        return f"{a.year}년 {a.month}월 {a.day}일 ~ {tail}"
    return f"{_dot(a)}~{_dot(b, year=b.year != a.year)}"


def day_label(n: int, d: date, style: str) -> str:
    if style == "iso":
        return f"{n}일차 {d.isoformat()}"
    if style == "korean":
        return f"{n}일차 {d.year}년 {d.month}월 {d.day}일"
    return f"{n}일차 {_dot(d)}"


def period_text(s: Spec, days: int | None = None) -> str:
    n = s.days if days is None else days
    return f"{date_range(s.start, s.start + timedelta(days=n - 1), s.date_style)}({n}일간)"


def all_programs(s: Spec) -> list[tuple[str, str, str]]:
    return s.programs + ([night_program()] if s.night else [])


def staffing_line(s: Spec) -> str:
    parts = [f"참가 인원 {s.basis or s.participants}명 기준", f"운영요원 {s.staff}명"]
    if s.safety_staff:
        parts.append(f"안전요원 {s.safety_staff}명")
    return " · ".join(parts)


def plan_staff_line(s: Spec) -> str:
    line = f"운영요원 {s.staff}명(응급처치 교육 이수자 포함)"
    return line + (f", 안전요원 {s.safety_staff}명" if s.safety_staff else "")


SAFETY_CONCRETE = [
    "행사 전 안전교육 실시, 프로그램별 안전 수칙 안내",
    "비상 연락망 구성, 응급 조치 담당자 지정, 인근 병원 이송 체계 마련",
    "사고 발생 시 즉시 보고 및 공단 상황실 통보, 사고 대응 기록 작성",
]
SAFETY_VAGUE = [
    "안전에 유의하여 행사를 운영한다.",
    "문제가 생기면 상황에 맞게 대처한다.",
]
NIGHT_SAFETY_TEXT = [
    "안내 인력: 운영요원 2명이 무대 주변과 출입구에서 관람객을 안내한다.",
    "조명: 이동 구간과 계단에 유도등을 켜고 무대 주변을 밝게 비춘다.",
    "귀가 동선: 공연이 끝나면 정문 방향 한 길로 안내하고 마지막 인원까지 확인한다.",
]
NIGHT_SAFETY_SCAN = [["구분", "인원", "비고"], ["운영요원", "2명", "출입 통제"], ["조명", "유도등", "계단 구간"]]
CONSULT_LINE = "구청장 승인 및 현장 책임자 배치 협의 완료"


def setup_lines(s: Spec) -> list[str]:
    spot = s.place.split()[-1]
    return [f"설치 위치: {spot} 북측, 무대 1동과 천막 {4 + int(s.no[-2:]) % 3}동",
            "전기 설비는 발전기 1대와 누전 차단기를 쓰고 전선은 덮개로 가림",
            "철거는 마지막 날 18:00까지 마치고 바닥을 원래대로 정리"]


def plan_sections(s: Spec) -> list[tuple[str, list[str] | None, list[list[str]] | None]]:
    """(heading, bullet lines, table) in document order. Shared by the HWPX and PDF plans."""
    overview = [f"행사명: {s.event}", f"행사 유형: {EVENT_TYPE}", f"{s.label('참가 대상')}: {s.target}",
                f"{s.label('참가 인원')}: {s.participants}명", f"{s.label('행사 기간')}: {period_text(s)}",
                f"{s.label('행사 장소')}: {s.place}"]
    table = [["세부 프로그램", "내용", "소요 시간"], *[list(p) for p in all_programs(s)]]
    staff = [plan_staff_line(s)]
    if s.manager:
        staff.append(f"현장 책임자: {s.manager_name} {s.phone}")
    heads: list[tuple[str, list[str] | None, list[list[str]] | None]] = [
        ("행사 개요", overview, None),
        ("프로그램 내용", None, table),
        ("행사 목적", list(s.goals), None),
    ]
    if s.setup:
        heads.append(("시설물 설치 계획", setup_lines(s), None))
    heads.append(("운영요원 배치", staff, None))
    if s.consult:
        heads.append(("구청 협의", [CONSULT_LINE], None))
    heads.append(("안전관리 계획", SAFETY_CONCRETE if s.safety == "concrete" else SAFETY_VAGUE, None))
    return [(f"{i}. {h}", lines, tbl) for i, (h, lines, tbl) in enumerate(heads, start=1)]


# ---------------------------------------------------------------------------
# PDF writer (PyMuPDF, real text pages)
# ---------------------------------------------------------------------------

class Doc(Pdf):
    """make_samples.Pdf plus headings, bullets, page breaks and fixed metadata."""

    def heading(self, text: str) -> None:
        self.room(40)
        self.y += 6
        self.page.insert_text((72, self.y), text, fontname="mgb", fontsize=14)
        self.y += 28

    def bullet(self, text: str) -> None:
        self.room(24)
        self.line(f"□ {text}")

    def room(self, h: float) -> None:
        if self.page is None or self.y + h > 790:
            self.new_page()

    def save(self, path: Path) -> None:
        self.doc.set_metadata({"title": "", "author": "가상 사례", "creationDate": "D:20261001090000",
                               "modDate": "D:20261001090000", "producer": "make_eval_set"})
        super().save(path)


def scanned_document(path: Path, title: str, rows: list[list[str]], col: float = 170) -> None:
    """A scanned page: title and table as one low-resolution image, no text layer and no fonts."""
    tmp = fitz.open()
    width = col * len(rows[0]) + 8
    p = tmp.new_page(width=width, height=26 * len(rows) + 48)
    p.insert_font(fontname="mg", fontfile=FONT)
    p.insert_text((6, 24), title, fontname="mg", fontsize=15)
    y = 40
    for r in rows:
        x = 4
        for cell in r:
            p.draw_rect(fitz.Rect(x, y, x + col, y + 26), color=(0.2, 0.2, 0.2), width=0.8)
            p.insert_text((x + 5, y + 17), cell, fontname="mg", fontsize=10)
            x += col
        y += 26
    pix = p.get_pixmap(dpi=90)
    out = fitz.open()
    page = out.new_page(width=595, height=842)
    page.insert_image(fitz.Rect(60, 72, 60 + p.rect.width, 72 + p.rect.height), pixmap=pix)
    out.set_metadata({"author": "가상 사례", "creationDate": "D:20261001090000", "modDate": "D:20261001090000"})
    path.parent.mkdir(parents=True, exist_ok=True)
    out.save(path, garbage=4, deflate=True)
    out.close()
    tmp.close()


# ---------------------------------------------------------------------------
# document builders. Each returns {fact: page} for the gold evidence locations.
# ---------------------------------------------------------------------------

PAPER_LIST = ["행사계획서", "행사일정표", "운영요원 배치표", "교육 이수 확인서", "배상책임보험 가입증명서"]


def hwpx(markdown: str, path: Path, preset: str = "계획서", extra: list[str] | None = None) -> None:
    kordoc_bridge.generate_hwpx(markdown, path, preset=preset, extra=extra)


def build_application(s: Spec, path: Path) -> dict[str, int]:
    rows = [["신청 구분", "신규 신청"], ["접수 번호", f"제{s.no}호(가상)"], ["기관명", s.org], ["행사명", s.event],
            ["행사 유형", EVENT_TYPE], [s.label("참가 대상"), s.target], [s.label("참가 인원"), f"{s.participants}명"],
            [s.label("행사 기간"), period_text(s)], [s.label("행사 장소"), s.place]]
    title = s.title_of("application", "공공시설 행사 사용 신청서")
    if s.fmt("application") == "hwpx":
        md = f"# {title}\n\n| 항목 | 내용 |\n| --- | --- |\n" + "".join(f"| {a} | {b} |\n" for a, b in rows)
        md += "\n## 제출 서류\n\n" + "".join(f"- {p} 1부\n" for p in PAPER_LIST)
        hwpx(md, path, preset="기안문", extra=["--no-end-mark"])
    else:
        d = Doc()
        d.new_page()
        d.title(title)
        d.table([["항목", "내용"], *rows], [130, 320])
        d.line("제출 서류: " + ", ".join(PAPER_LIST))
        d.save(path)
    return {}


def build_plan(s: Spec, path: Path) -> dict[str, int]:
    sections = plan_sections(s)
    title = s.title_of("plan", "행사계획서")
    if s.fmt("plan") == "hwpx":
        md = [f"# {title}", "", f"> {s.event}의 행사 계획을 제출함", ""]
        for head, lines, table in sections:
            md += [f"## {head}", ""]
            if lines:
                md += [f"- {ln}" for ln in lines] + [""]
            if table:
                md.append("| " + " | ".join(table[0]) + " |")
                md.append("| " + " | ".join("---" for _ in table[0]) + " |")
                md += ["| " + " | ".join(r) + " |" for r in table[1:]] + [""]
        hwpx("\n".join(md), path, preset="계획서")
        return {"setup": 1, "safety_plan": 1, "staff": 1, "consult": 1}
    # two-page PDF: overview, programmes and purpose on page 1; the rest on page 2
    d = Doc()
    d.new_page()
    d.title(title)
    pages: dict[str, int] = {}
    for head, lines, table in sections:
        if head.startswith("4."):
            d.new_page()
        d.heading(head)
        for ln in lines or []:
            d.bullet(ln)
        if table:
            d.table(table, [150, 190, 110])
        key = ("setup" if "설치" in head else "safety_plan" if "안전관리" in head else
               "staff" if "운영요원 배치" in head else "consult" if "구청 협의" in head else None)
        if key:
            pages[key] = d.doc.page_count
    d.save(path)
    return pages


def _day_rows(s: Spec, days: int) -> list[list[list[str]]]:
    """Daytime rows per day; every daytime programme unit appears exactly once.
    Day 1 holds one unit after the opening, middle days up to two, the last day the rest before the closing."""
    queue = [p[0] for p in s.programs]
    slots: list[list[tuple[str, str]]] = [[("13:00~14:00", "개회 및 안전 안내")]] + [[] for _ in range(days - 1)]
    if queue:
        slots[0].append(("14:00~16:00", queue.pop(0)))
    for di in range(1, days - 1):
        for t in ("09:00~11:00", "14:00~16:00"):
            if queue:
                slots[di].append((t, queue.pop(0)))
    last = ["09:00~10:00", "10:00~11:00", "11:00~12:00"]
    while queue:
        slots[-1].append((last.pop(0) if last else "13:00~14:00", queue.pop(0)))
    slots[-1].append(("12:00~12:30" if days > 1 else "16:00~16:30", "정리 및 폐회"))
    return [[["시간", "프로그램", "장소"], *[[t, p, "행사장"] for t, p in day]] for day in slots]


def _night_block(d: Doc, s: Spec, day: int, title: str) -> int:
    """Page 2: the evening programme of `day` and its safety plan (text or a scanned table). Returns the page."""
    d.new_page()
    d.title(f"{title}(2쪽)")
    d.line(f"{day}일차 야간 프로그램", bold=True)
    d.table([["시간", "프로그램", "장소"], ["20:00~21:00", night_program()[0], "무대 앞"]], [110, 200, 140])
    if s.night == "text":
        d.heading("야간 프로그램 안전 계획")
        for ln in NIGHT_SAFETY_TEXT:
            d.line(ln)
    else:
        d.line("야간 프로그램 안전 배치(스캔본 첨부)", bold=True)
        d.scanned_table_image(NIGHT_SAFETY_SCAN)
    return d.doc.page_count


def build_schedule(s: Spec, path: Path) -> dict[str, int]:
    days = s.sched_days if s.sched_days is not None else s.days
    title = s.title_of("schedule", "행사일정표")
    rows = _day_rows(s, days)
    night_day = 1 if days >= 3 else 0  # index of the day whose evening holds the evening programme
    if s.fmt("schedule") == "hwpx":
        assert not s.night, "HWPX schedules carry no evening programme in this set"
        md = [f"# {title}", "", f"- 행사명: {s.event}", f"- 행사 기간: {period_text(s, days)}", ""]
        for i, table in enumerate(rows):
            md += [f"## {day_label(i + 1, s.start + timedelta(days=i), s.date_style)}", ""]
            md += ["| " + " | ".join(r) + " |" for r in table[:1]]
            md.append("| --- | --- | --- |")
            md += ["| " + " | ".join(r) + " |" for r in table[1:]] + [""]
        hwpx("\n".join(md), path, preset="보고서")
        return {}
    d = Doc()
    d.new_page()
    d.title(title)
    d.line(f"행사명: {s.event}   행사 기간: {period_text(s, days)}")
    pages: dict[str, int] = {}
    for i, table in enumerate(rows):
        if s.night and i == night_day + 1:
            pages["night_safety"] = _night_block(d, s, night_day + 1, title)
        d.room(40 + 24 * len(table))
        d.line(day_label(i + 1, s.start + timedelta(days=i), s.date_style), bold=True)
        d.table(table, [110, 200, 140])
    d.save(path)
    return pages


def build_staffing(s: Spec, path: Path) -> dict[str, int]:
    title = s.title_of("staffing", "운영요원 배치표")
    rows = [list(r) for r in s.staff_rows()]
    if s.fmt("staffing") == "hwpx":
        md = [f"# {title}", "", f"- 행사명: {s.event}", f"- {staffing_line(s)}", "",
              "| 성명 | 역할 | 이수 교육 |", "| --- | --- | --- |", *["| " + " | ".join(r) + " |" for r in rows], "",
              f"- 현장 책임자 연락처: {s.phone}", ""]
        hwpx("\n".join(md), path, preset="보고서")
        return {"staff": 1}
    d = Doc()
    d.new_page()
    d.title(title)
    d.line(f"행사명: {s.event}")
    d.line(staffing_line(s))
    d.table([["성명", "역할", "이수 교육"], *rows], [110, 150, 190])
    d.line(f"현장 책임자 연락처: {s.phone}")
    d.save(path)
    return {"staff": 1}


def build_qualification(s: Spec, path: Path) -> dict[str, int]:
    k = int(s.no[-2:])
    rows = [["성명", "이수 교육", "이수 번호"]] + [
        [n, course, f"가상-2026-{k * 10 + i + 1:04d}"] for i, (n, _r, course) in enumerate(s.staff_rows())]
    title = s.title_of("qualification", "교육 이수 확인서")
    if s.fmt("qualification") == "scan":
        scanned_document(path, title, [[r[0], r[1]] for r in rows])
        return {}
    d = Doc()
    d.new_page()
    d.title(title)
    d.table(rows, [110, 170, 170])
    d.line("발급 기관: 가상안전교육원")
    d.save(path)
    return {}


def build_insurance(s: Spec, path: Path) -> dict[str, int]:
    a = s.ins_start or s.start - timedelta(days=20)
    b = s.ins_end or s.end + timedelta(days=20)
    two = s.fmt("insurance") == "pdf2"
    d = Doc()
    d.new_page()
    d.title(s.title_of("insurance", "배상책임보험 가입증명서"))
    d.line(f"계약자: {s.org}")
    d.line(f"증권번호: 가상-{s.no}-01")
    if two:
        d.line("보장 내용은 다음 쪽에 적었습니다.")
        d.new_page()
        d.heading("보장 내용")
    d.line(f"피보험자: {s.event} 참가 시민 및 운영요원")
    d.line(f"보장 기간: {date_range(a, b, s.date_style)}")
    d.table([["담보", "보장 금액"], ["대인 배상(1인당)", s.person_limit], ["상해 의료비", "500만 원"]], [200, 200])
    d.line("위 내용과 같이 보험에 가입하였음을 증명합니다.")
    d.line(f"가상손해보험(주) 발급 · {_dot(a)}")
    d.save(path)
    page = 2 if two else 1
    return {"insurance": page}


def build_safety_doc(s: Spec, path: Path) -> dict[str, int]:
    md = ["# 안전관리계획서", "", f"- 행사명: {s.event}", "", "## 1. 비상 연락 체계", "",
          "- 총괄 운영요원 → 공단 상황실 → 구급 담당 순으로 연락", "- 비상 연락망은 행사 전날 운영요원 모두에게 안내", "",
          "## 2. 응급 조치와 사고 대응", "", "- 응급 조치 담당 운영요원 2명 지정, 구급함 2곳 비치",
          "- 사고 발생 시 즉시 행사 중지, 119 신고, 인근 병원 이송, 공단 상황실 통보", ""]
    hwpx("\n".join(md), path, preset="계획서")
    return {"safety_doc": 1}


def build_brochure(s: Spec, path: Path) -> dict[str, int]:
    d = Doc()
    d.new_page()
    d.title("단체 소개")
    d.line(f"단체명: {s.org}")
    d.line("소개: 가상의 시민 모임으로 해마다 가을에 공원에서 시민과 함께하는 행사를 엽니다.")
    d.line("찾아오는 길: 가상시 가상로 100 (대중교통 이용 시 가상역 2번 출구)")
    d.save(path)
    return {}


BUILDERS = {
    "application": build_application, "plan": build_plan, "schedule": build_schedule,
    "staffing": build_staffing, "qualification": build_qualification, "insurance": build_insurance,
    "safety": build_safety_doc, "brochure": build_brochure,
}


# ---------------------------------------------------------------------------
# the 20 cases (the gold answers live in `expect`; every item not listed is 충족)
# ---------------------------------------------------------------------------

GOALS = ("시민이 함께 어울리며 이웃과 가까워진다.", "지역 예술 단체와 시민이 가을 문화를 나눈다.")
WALK = [("공원 걷기", "공원 둘레길 3km 함께 걷기", "2시간"), ("체험 마당", "전통 놀이와 만들기 체험", "2시간"),
        ("시민 장기 자랑", "참가 시민 공연과 시상", "1시간")]
MUSIC = [("마을 합창 무대", "마을 합창단과 시민 합창", "2시간"), ("악기 체험 마당", "타악기를 직접 쳐 보는 체험", "2시간"),
         ("작은 음악회", "지역 연주자 공연", "1시간")]
SHOW = [("거리 공연", "마술과 인형극 공연", "2시간"), ("시민 장기 자랑", "참가 시민 공연과 시상", "2시간"),
        ("어울림 마당", "소감 나누기와 단체 사진", "1시간")]
EXHIBIT = [("그림 전시", "시민 그림과 사진 전시", "2시간"), ("전통 놀이 체험", "투호와 제기차기 체험", "2시간"),
           ("작품 이야기 마당", "출품자가 작품을 소개", "1시간")]
SHARE = [("나눔 마당", "쓰던 책과 장난감 나누기", "2시간"), ("체험 마당", "재활용 만들기 체험", "2시간"),
         ("어울림 음악회", "시민 연주와 합창", "1시간")]

OPEN = "시민 누구나"
_SUPP = "supplement"


def _cases() -> list[Spec]:
    D = date
    return [
        Spec("2026-7001", "가을빛축제", "가상솔빛시민회", "가을빛 축제", OPEN, 120, D(2026, 10, 21), 3,
             WALK, staff=4, safety_staff=2, goals=GOALS, night="text", extras=("brochure",),
             defects=("complete", "night_text_plan", "other_document")),
        Spec("2026-7002", "강변음악회", "가상물결음악협동조합", "강변 음악회", "가상시 시민 누구나", 60, D(2026, 11, 4), 2,
             MUSIC, staff=2, goals=GOALS, date_style="iso", layout="root",
             formats={"application": "pdf", "plan": "pdf2", "qualification": "scan"},
             names={"qualification": "이수증사본.pdf"}, extras=("safety_doc",),
             defects=("complete", "pdf_plan_two_pages", "scanned_qualification", "separate_safety_plan", "iso_dates",
                      "files_at_zip_root")),
        Spec("2026-7003", "숲길걷기한마당", "가상푸른숲걷기모임", "숲길 걷기 한마당", OPEN, 90, D(2026, 10, 28), 3,
             WALK, staff=3, goals=GOALS, night="text", layout="nested", junk=True,
             formats={"staffing": "hwpx"},
             names={"application": "첨부1.hwpx", "plan": "첨부3.hwpx", "schedule": "붙임2.pdf",
                    "staffing": "scan_001.hwpx", "qualification": "scan_002.pdf", "insurance": "문서4.pdf"},
             titles={"schedule": "세부 운영 일정", "staffing": "운영 인력 현황", "insurance": "행사 배상책임 가입 확인서",
                     "qualification": "교육 이수 확인 자료"},
             defects=("complete", "night_text_plan", "noisy_file_names", "untypical_titles", "nested_folders",
                      "junk_file")),
        Spec("2026-7004", "전통놀이마당", "가상한울문화모임", "전통 놀이 마당", OPEN, 100, D(2026, 11, 11), 3,
             EXHIBIT, staff=4, safety_staff=2, goals=GOALS, omit=("application",), person_limit="1억 2천만 원",
             defects=("missing_application", "money_mixed_units")),
        Spec("2026-7005", "나눔마당", "가상맑은강나눔봉사회", "나눔 마당", OPEN, 75, D(2026, 11, 18), 2,
             SHARE, staff=3, goals=GOALS, omit=("plan",), layout="root",
             defects=("missing_plan", "files_at_zip_root"),
             expect={"A-01": (_SUPP, "plan_missing"), "A-02": (_SUPP, "plan_missing"), "A-03": (_SUPP, "plan_missing"),
                     "C-04": (_SUPP, "plan_missing"), "D-01": (_SUPP, "plan_missing"),
                     "D-02": (_SUPP, "no_manager_without_plan")},
             note="Only the application states target, head count, period and venue."),
        Spec("2026-7006", "공원그림전시회", "가상파랑미술모임", "공원 그림 전시회", OPEN, 80, D(2026, 10, 14), 3,
             EXHIBIT, staff=3, goals=GOALS, omit=("schedule",),
             defects=("missing_schedule",),
             expect={"A-02": (_SUPP, "schedule_missing"), "A-03": (_SUPP, "schedule_missing")}),
        Spec("2026-7007", "시민체험한마당", "가상새벽별체험모임", "시민 체험 한마당", OPEN, 96, D(2026, 11, 25), 3,
             SHARE, staff=4, goals=GOALS, omit=("staffing",),
             defects=("missing_staffing",),
             expect={"B-02": (_SUPP, "staffing_missing")},
             note="Training comes from the training certificate, safety staff from the plan."),
        Spec("2026-7008", "불빛음악회", "가상은하음악모임", "불빛 음악회", OPEN, 110, D(2026, 12, 2), 3,
             MUSIC, staff=4, safety_staff=2, goals=GOALS, night="scan", omit=("qualification",),
             person_limit="90,000,000원",
             defects=("missing_qualification", "night_scan_only", "limit_low"),
             expect={"C-03": (_SUPP, "limit_low"), "C-05": ("defer", "night_scan_only")}),
        Spec("2026-7009", "마을역사전시", "가상옛길문화회", "마을 역사 전시", "가상시 시민 누구나", 70, D(2026, 11, 25), 2,
             EXHIBIT, staff=3, goals=GOALS, omit=("insurance",), formats={"schedule": "hwpx"},
             defects=("missing_insurance", "hwpx_schedule"),
             expect={"C-02": (_SUPP, "insurance_missing"), "C-03": (_SUPP, "insurance_missing")}),
        Spec("2026-7010", "초록걷기축제", "가상초록걷기모임", "초록 걷기 축제", OPEN, 160, D(2026, 10, 21), 3,
             WALK, staff=5, safety_staff=2, goals=GOALS, basis=140, layout="wrapped",
             defects=("basis_mismatch", "nested_folders"),
             expect={"B-02": ("mismatch", "basis_mismatch")}),
        Spec("2026-7011", "미리내공연마당", "가상미리내공연모임", "미리내 공연 마당", OPEN, 170, D(2026, 11, 4), 3,
             SHOW, staff=3, safety_staff=1, goals=GOALS, night="text", duplicate="plan",
             formats={"staffing": "hwpx"},
             defects=("staff_short", "night_text_plan", "duplicate_file"),
             expect={"B-02": (_SUPP, "staff_short")}),
        Spec("2026-7012", "강변걷기대회", "가상너울걷기모임", "강변 걷기 대회", OPEN, 64, D(2026, 11, 10), 3,
             WALK, staff=3, goals=GOALS, ins_start=D(2026, 11, 11), ins_end=D(2026, 12, 10), date_style="korean",
             formats={"plan": "pdf2"},
             defects=("insurance_late_start", "pdf_plan_two_pages", "korean_dates"),
             expect={"C-02": (_SUPP, "insurance_late_start")}),
        Spec("2026-7013", "언덕길걷기", "가상높은뫼걷기모임", "언덕길 걷기", OPEN, 84, D(2026, 10, 21), 3,
             WALK, staff=3, goals=GOALS, ins_start=D(2026, 10, 1), ins_end=D(2026, 10, 22), person_limit="5천만 원",
             labels={"참가 인원": "참여 인원", "행사 기간": "운영 기간"},
             defects=("insurance_early_end", "limit_low", "label_synonyms"),
             expect={"C-02": (_SUPP, "insurance_early_end"), "C-03": (_SUPP, "limit_low")}),
        Spec("2026-7014", "마을문화마당", "가상여울문화모임", "마을 문화 마당", OPEN, 88, D(2026, 11, 18), 3,
             EXHIBIT, staff=3, goals=GOALS, person_limit="9천만 원", formats={"insurance": "pdf2"},
             names={"schedule": "일정.pdf", "insurance": "보험증권_사본.pdf"},
             defects=("limit_low", "insurance_two_pages", "noisy_file_names"),
             expect={"C-03": (_SUPP, "limit_low")}),
        Spec("2026-7015", "시민장기자랑", "가상하늘길공연모임", "시민 장기 자랑 한마당", OPEN, 72, D(2026, 11, 18), 3,
             SHOW, staff=3, goals=GOALS, sched_days=2, formats={"application": "pdf"},
             defects=("period_mismatch",),
             expect={"A-03": ("mismatch", "period_mismatch")}),
        Spec("2026-7016", "강가체험마당", "가상잔물결체험모임", "강가 체험 마당", "시민과 방문객 누구나", 58, D(2026, 10, 28), 2,
             SHARE, staff=2, safety_staff=0, goals=GOALS, formats={"plan": "pdf2"},
             defects=("no_safety_staff", "pdf_plan_two_pages"),
             expect={"B-03": (_SUPP, "no_safety_staff")}),
        Spec("2026-7017", "손공예체험마당", "가상솜씨공예모임", "손공예 체험 마당", OPEN, 66, D(2026, 12, 9), 2,
             EXHIBIT, staff=3, goals=GOALS, setup=False, safety="vague",
             labels={"참가 대상": "참여 대상", "행사 장소": "행사장소"},
             defects=("no_setup_plan", "vague_safety_plan", "label_synonyms"),
             expect={"D-01": (_SUPP, "no_setup_plan"), "C-04": (_SUPP, "vague_safety_plan")}),
        Spec("2026-7018", "어울림공연제", "가상한빛공연모임", "어울림 공연제", OPEN, 92, D(2026, 12, 2), 3,
             SHOW, staff=4, goals=GOALS, consult=False, person_limit="100,000,000원",
             defects=("no_consult", "money_in_digits"),
             expect={"D-02": (_SUPP, "no_consult")}),
        Spec("2026-7019", "다솜걷기대회", "가상다솜걷기모임", "다솜 걷기 대회", "회원 전용", 320,
             D(2026, 11, 25), 2, WALK, staff=7,
             goals=("모임 회원이 함께 걸으며 건강을 챙긴다.", "회원끼리 한 해의 모임 일을 돌아본다."),
             bundle="2026-7019_2026-7020.zip", cp949=True,
             defects=("over_capacity", "members_only", "two_cases_in_one_zip", "cp949_names"),
             expect={"A-04": (_SUPP, "over_capacity"), "A-01": (_SUPP, "members_only")},
             note="320 people against a capacity of 300; seven staff, so the ratio of B-02 is met."),
        Spec("2026-7020", "밤빛음악회", "가상별누리음악모임", "밤빛 음악회", OPEN, 100, D(2026, 12, 9), 3,
             MUSIC, staff=4, goals=GOALS, night="scan", bundle="2026-7019_2026-7020.zip", cp949=True,
             defects=("night_scan_only", "two_cases_in_one_zip", "cp949_names"),
             expect={"C-05": ("defer", "night_scan_only")}),
    ]


CASES: list[Spec] = _cases()


# ---------------------------------------------------------------------------
# gold
# ---------------------------------------------------------------------------

def _item_gold(s: Spec) -> dict[str, dict[str, object]]:
    out: dict[str, dict[str, object]] = {}
    for item in ITEMS:
        verdict, tag = s.expect.get(item, ("met", "consistent"))
        model = item in MODEL_ITEMS
        if item == "C-05" and not s.night:
            tag = "not_applicable"
            model = False          # decided by the applicability precondition, no semantic judgment
        if item in ("A-01", "C-04") and tag == "plan_missing":
            model = False          # follows from the missing plan alone
        if item == "C-05" and s.night == "text":
            tag = "night_text_plan"
        out[item] = {"verdict": verdict, "tag": tag, "model": model}
    return out


def _evidence_gold(s: Spec, pages: dict[str, dict[str, int]]) -> dict[str, list[dict[str, object]]]:
    """Unambiguous evidence locations (doc type + page) for items where one document decides."""
    present = {dt for dt in pages}
    ev: dict[str, list[dict[str, object]]] = {}
    if "insurance" in present:
        p = pages["insurance"].get("insurance", 1)
        ev["C-02"] = [{"doc_type": "insurance", "page": p}]
        ev["C-03"] = [{"doc_type": "insurance", "page": p}]
    if "plan" in present:
        pp = pages["plan"]
        if s.setup:
            ev["D-01"] = [{"doc_type": "plan", "page": pp.get("setup", 1)}]
        c04 = [{"doc_type": "plan", "page": pp.get("safety_plan", 1)}]
        if "safety" in present:
            c04.append({"doc_type": "safety", "page": 1})
        ev["C-04"] = c04
        if s.manager and s.consult:
            ev["D-02"] = [{"doc_type": "plan", "page": pp.get("staff", 1)},
                          {"doc_type": "plan", "page": pp.get("consult", 1)}]
    if s.safety_staff:
        locs = []
        if "staffing" in present:
            locs.append({"doc_type": "staffing", "page": 1})
        if "plan" in present:
            locs.append({"doc_type": "plan", "page": pages["plan"].get("staff", 1)})
        if locs:
            ev["B-03"] = locs
    if s.night and "schedule" in present and "night_safety" in pages["schedule"]:
        ev["C-05"] = [{"doc_type": "schedule", "page": pages["schedule"]["night_safety"]}]
    # deduplicate locations
    return {k: [dict(t) for t in dict.fromkeys(tuple(sorted(x.items())) for x in v)] for k, v in ev.items()}


# ---------------------------------------------------------------------------
# zip writing
# ---------------------------------------------------------------------------

class _Cp949Info(zipfile.ZipInfo):
    """Entry name stored in CP949 without the UTF-8 flag (Korean Windows zip tools)."""

    def _encodeFilenameFlags(self):  # noqa: N802 - zipfile's own hook name
        return self.filename.encode("cp949"), self.flag_bits & ~0x800


def _write(zf: zipfile.ZipFile, arcname: str, data: bytes, cp949: bool) -> None:
    info = (_Cp949Info if cp949 else zipfile.ZipInfo)(arcname, date_time=ZIP_TIME)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = 0o644 << 16
    zf.writestr(info, data)


def _arc_prefix(s: Spec) -> str:
    return {"folder": f"{s.folder}/", "root": "", "nested": f"{s.folder}/1차 제출/첨부파일/",
            "wrapped": f"제출서류 받은 폴더/{s.folder}/서류/"}[s.layout]


# ---------------------------------------------------------------------------
# build
# ---------------------------------------------------------------------------

def build_case(s: Spec, work: Path) -> tuple[list[tuple[str, Path]], dict[str, object]]:
    """Write one case's files. Returns ([(arcname, path)], gold entry)."""
    folder = work / s.no
    if folder.exists():
        shutil.rmtree(folder)
    folder.mkdir(parents=True)
    pages: dict[str, dict[str, int]] = {}
    docs: dict[str, str] = {}
    files: list[tuple[str, Path]] = []
    prefix = _arc_prefix(s)
    kinds = [dt for dt in REQUIRED if dt not in s.omit]
    if "safety_doc" in s.extras:
        kinds.append("safety")
    if "brochure" in s.extras:
        kinds.append("brochure")
    for dt in kinds:
        name = s.name(dt)
        path = folder / name
        pages[dt if dt != "brochure" else "other"] = BUILDERS[dt](s, path)
        docs[name] = "other" if dt == "brochure" else dt
        files.append((prefix + name, path))
    duplicates = []
    if s.duplicate:
        src = folder / s.name(s.duplicate)
        copy = folder / f"{src.stem}_사본{src.suffix}"
        shutil.copyfile(src, copy)
        files.append((prefix + copy.name, copy))
        duplicates.append({"file": copy.name, "same_as": src.name})
    ignored = []
    if s.junk:
        junk = folder / "Thumbs.db"
        junk.write_bytes(b"\x00" * 64)
        files.append((prefix + "Thumbs.db", junk))
        ignored.append("Thumbs.db")
    gold = {
        "case_no": s.no,
        "title": s.title,
        "bundle": s.bundle or f"{s.no}.zip",
        "defects": list(s.defects),
        "note": s.note,
        "documents": docs,
        "duplicates": duplicates,
        "ignored": ignored,
        "missing_docs": [dt for dt in REQUIRED if dt in s.omit],
        "items": _item_gold(s),
        "evidence": _evidence_gold(s, {k: v for k, v in pages.items() if k != "other"}),
        "facts": {
            "participants": s.participants, "target": s.target,
            "period": [s.start.isoformat(), s.end.isoformat()], "days": s.days,
            "schedule_days": None if "schedule" in s.omit else (s.sched_days or s.days),
            "staffing_basis": None if "staffing" in s.omit else (s.basis or s.participants),
            "staff": s.staff, "required_staff": max(1, math.ceil(s.participants / PER_STAFF)),
            "safety_staff": s.safety_staff, "person_limit": s.person_limit, "night": s.night,
            "insurance_period": None if "insurance" in s.omit else [
                (s.ins_start or s.start - timedelta(days=20)).isoformat(),
                (s.ins_end or s.end + timedelta(days=20)).isoformat()],
            "setup": s.setup, "consult": s.consult, "safety_plan": s.safety,
            "formats": {dt: s.fmt(dt) for dt in kinds if dt != "brochure"},
        },
    }
    return files, gold


def build(out: Path = OUT, only: list[str] | None = None) -> dict[str, object]:
    """Write the bundles and gold.json into `out`. Returns the gold document.
    `only`: case numbers to build (tests); a shared bundle is built whole."""
    out = Path(out)
    if out.exists():
        shutil.rmtree(out)
    work = out / "_work"
    work.mkdir(parents=True)
    bundles: dict[str, list[tuple[Spec, list[tuple[str, Path]]]]] = {}
    golds = []
    picked = {s.bundle or f"{s.no}.zip" for s in CASES if only is None or s.no in only}
    for s in CASES:
        if (s.bundle or f"{s.no}.zip") not in picked:
            continue
        files, gold = build_case(s, work)
        golds.append(gold)
        bundles.setdefault(s.bundle or f"{s.no}.zip", []).append((s, files))
    for zname, members in bundles.items():
        with zipfile.ZipFile(out / zname, "w", zipfile.ZIP_DEFLATED) as zf:
            for s, files in members:
                for arc, path in files:
                    _write(zf, arc, path.read_bytes(), s.cp949)
    shutil.rmtree(work)
    doc = {
        "set": SET_ID,
        "fictional": True,
        "description": f"가상 평가 세트 {len(golds)}건(실제 사례 아님). 정답은 사례 설계서이며 파이프라인 실행 결과에서 만들지 않았다.",
        "criteria": dict(CRITERIA),
        "standard": {"capacity": CAPACITY, "participants_per_staff": PER_STAFF, "min_person_limit": MIN_LIMIT},
        "items": ITEMS,
        "model_items": sorted(MODEL_ITEMS),
        "required_docs": REQUIRED,
        "bundles": [{"file": z, "cases": [s.no for s, _ in m]} for z, m in bundles.items()],
        "cases": golds,
    }
    (out / "gold.json").write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    return doc


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    g = build()
    for b in g["bundles"]:
        print(f"{b['file']}: {', '.join(b['cases'])}")
    print(f"gold: {OUT / 'gold.json'} ({len(g['cases'])} cases)")
