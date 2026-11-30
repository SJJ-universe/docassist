"""Build the fictional example bundles used for development, tests and demos.

All people, organisations, places, numbers and documents here are FICTIONAL (가상 사례). Names are common
placeholder names; phone numbers use the 010-0000 style test range pattern.

Case 2026-0731 (a citizens' group asks to hold a three-day autumn festival on a park lawn, 변경 신청) is
built so that the expected outcome is known:
  - 교육 이수 확인서 is missing                              -> missing document
  - plan says 180 participants, staffing table is for 150   -> B-02 불일치
  - insurance covers 2026-09-01..2026-10-17, the event is 10-16..10-18 -> C-02 보완 필요
  - the safety plan of the evening programme is a scanned table image (no text layer) -> C-05 판단 유보
  - everything else is consistent                           -> 충족
The supplement (추가제출) for 2026-0731 fixes staffing and insurance and adds the training certificates.
Case 2026-0802 is a second, complete case so grouping can be demonstrated.

Writing rules of the example papers (tests/test_example_papers.py checks them):
  1. the words 승인, 협의, 동의, 결재 occur only in the plan section «구청 협의»;
  2. a case without an evening programme never holds the word «야간» or a start at 20:00 or later;
  3. the heading word «설치» occurs only in the plan section «시설물 설치 계획»;
  4. the type field never holds a word that starts with 비;
  5. staff training is written as «… 교육 이수»;
  6. every organisation name starts with 가상.

    python -m samples.make_samples            # writes samples/out/*.zip
"""

from __future__ import annotations

import shutil
import sys
import zipfile
from pathlib import Path

import fitz  # PyMuPDF

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "out"
sys.path.insert(0, str(ROOT.parent))

from docassist import kordoc_bridge  # noqa: E402

FONT = "C:/Windows/Fonts/malgun.ttf"
FONT_BOLD = "C:/Windows/Fonts/malgunbd.ttf"

# ---------------------------------------------------------------------------
# HWPX documents (generated with kordoc from Markdown)
# ---------------------------------------------------------------------------

APPLICATION_0731 = """# 공공시설 행사 사용 신청서

| 항목 | 내용 |
| --- | --- |
| 신청 구분 | 변경 신청 |
| 접수 번호 | 제2026-0731호(가상) |
| 기관명 | 가상한마음시민회 |
| 행사명 | 한마음 가을 축제 |
| 행사 유형 | 일반단체 · 야외형 |
| 참가 대상 | 시민 누구나 |
| 참가 인원 | 180명 |
| 행사 기간 | 2026. 10. 16.~10. 18.(3일간) |
| 행사 장소 | 가상시 중앙공원 잔디광장 |
| 변경 사유 | 참가 단체 추가에 따른 참가 인원 및 일정 조정 |

## 제출 서류

- 행사계획서 1부
- 행사일정표 1부
- 운영요원 배치표 1부
- 교육 이수 확인서 1부
- 배상책임보험 가입증명서 1부
"""

PLAN_0731 = """# 행사계획서

> 한마음 가을 축제의 행사 계획을 제출함

## 1. 행사 개요

- 행사명: 한마음 가을 축제
- 행사 유형: 일반단체 · 야외형
- 참가 대상: 시민 누구나
- 참가 인원: 180명
- 행사 기간: 2026. 10. 16.~10. 18.(3일간)
- 행사 장소: 가상시 중앙공원 잔디광장

## 2. 프로그램 내용

| 세부 프로그램 | 내용 | 소요 시간 |
| --- | --- | --- |
| 가을 걷기 | 공원 둘레길 3km 함께 걷기 | 2시간 |
| 전통 놀이 체험 | 투호·제기차기 체험 마당 | 2시간 |
| 불빛 공연 | 조명 공연과 마을 합창 | 1시간 |
| 시민 장기 자랑 | 참가 시민 공연과 시상 | 1시간 |

## 3. 행사 목적

- 시민이 함께 걷고 어울리며 이웃과 가까워진다.
- 지역 예술 단체의 공연으로 가을 문화를 나눈다.

## 4. 시설물 설치 계획

- 설치 위치: 잔디광장 북측, 무대 1동과 천막 6동
- 전기 설비는 발전기 1대와 누전 차단기를 쓰고 전선은 덮개로 가림
- 철거는 10. 18. 18:00까지 마치고 잔디를 원래대로 정리

## 5. 운영요원 배치

- 운영요원 4명(응급처치 교육 이수자 포함), 안전요원 1명
- 현장 책임자: 김민준 010-2345-6789

## 6. 구청 협의

- 구청장 승인 및 현장 책임자 배치 협의 완료

## 7. 안전관리 계획

- 행사 전 안전교육 실시, 프로그램별 안전 수칙 안내
- 비상 연락망 구성, 응급 조치 담당자 지정, 인근 병원 이송 체계 마련
- 사고 발생 시 즉시 보고 및 공단 상황실 통보
"""

APPLICATION_0802 = """# 공공시설 행사 사용 신청서

| 항목 | 내용 |
| --- | --- |
| 신청 구분 | 신규 신청 |
| 접수 번호 | 제2026-0802호(가상) |
| 기관명 | 가상마을음악협동조합 |
| 행사명 | 주말 마을 음악회 |
| 행사 유형 | 일반단체 · 야외형 |
| 참가 대상 | 시민 누구나 |
| 참가 인원 | 120명 |
| 행사 기간 | 2026. 11. 7.~11. 8.(2일간) |
| 행사 장소 | 가상시 강변광장 |
"""

PLAN_0802 = """# 행사계획서

## 1. 행사 개요

- 행사명: 주말 마을 음악회
- 행사 유형: 일반단체 · 야외형
- 참가 대상: 시민 누구나
- 참가 인원: 120명
- 행사 기간: 2026. 11. 7.~11. 8.(2일간)
- 행사 장소: 가상시 강변광장

## 2. 프로그램 내용

| 세부 프로그램 | 내용 | 소요 시간 |
| --- | --- | --- |
| 마을 합창 무대 | 마을 합창단과 시민 합창 | 2시간 |
| 악기 체험 마당 | 타악기를 직접 쳐 보는 체험 | 2시간 |

## 3. 행사 목적

- 마을 음악 단체와 시민이 함께 노래하고 연주하며 어울린다.

## 4. 시설물 설치 계획

- 설치 위치: 강변광장 중앙, 무대 1동과 천막 4동

## 5. 운영요원 배치

- 운영요원 3명(응급처치 교육 이수자 포함), 안전요원 1명
- 현장 책임자: 박지우 010-3456-7890

## 6. 구청 협의

- 구청장 승인 및 현장 책임자 배치 협의 완료

## 7. 안전관리 계획

- 행사 전 안전교육, 비상 연락망 구성, 응급 조치 담당자 지정
"""

# ---------------------------------------------------------------------------
# PDF documents (PyMuPDF, real pages)
# ---------------------------------------------------------------------------


class Pdf:
    def __init__(self) -> None:
        self.doc = fitz.open()
        self.page = None
        self.y = 0.0

    def new_page(self) -> None:
        self.page = self.doc.new_page(width=595, height=842)  # A4 portrait
        self.page.insert_font(fontname="mg", fontfile=FONT)
        self.page.insert_font(fontname="mgb", fontfile=FONT_BOLD)
        self.y = 72

    def title(self, text: str) -> None:
        self.page.insert_text((72, self.y), text, fontname="mgb", fontsize=18)
        self.y += 36

    def line(self, text: str, size: float = 11, bold: bool = False) -> None:
        self.page.insert_text((72, self.y), text, fontname="mgb" if bold else "mg", fontsize=size)
        self.y += size * 1.9

    def table(self, rows: list[list[str]], widths: list[float]) -> None:
        h = 24
        x0 = 72
        for r_i, r in enumerate(rows):
            x = x0
            for c_i, cell in enumerate(r):
                rect = fitz.Rect(x, self.y, x + widths[c_i], self.y + h)
                self.page.draw_rect(rect, color=(0, 0, 0), width=0.6)
                self.page.insert_text((x + 6, self.y + 16), cell, fontname="mgb" if r_i == 0 else "mg", fontsize=10)
                x += widths[c_i]
            self.y += h
        self.y += 16

    def scanned_table_image(self, rows: list[list[str]]) -> None:
        """Simulate a scanned table: render it to a low-res image with no text layer."""
        tmp = fitz.open()
        p = tmp.new_page(width=420, height=24 * len(rows) + 8)
        p.insert_font(fontname="mg", fontfile=FONT)
        y = 4
        for r in rows:
            x = 4
            for cell in r:
                p.draw_rect(fitz.Rect(x, y, x + 136, y + 24), color=(0.2, 0.2, 0.2), width=0.8)
                p.insert_text((x + 5, y + 16), cell, fontname="mg", fontsize=9)
                x += 136
            y += 24
        pix = p.get_pixmap(dpi=60)
        rect = fitz.Rect(72, self.y, 72 + 420, self.y + p.rect.height)
        self.page.insert_image(rect, pixmap=pix)
        self.y += p.rect.height + 16
        tmp.close()

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.doc.subset_fonts()  # embed only used glyphs (full Malgun Gothic is ~13 MB)
        self.doc.save(path, garbage=4, deflate=True)


EVENT_0731 = "한마음 가을 축제"
EVENT_0802 = "주말 마을 음악회"
ORG_0731 = "가상한마음시민회"
ORG_0802 = "가상마을음악협동조합"
SCHEDULE_COLS = [110, 200, 140]


def schedule_0731(path: Path) -> None:
    pdf = Pdf()
    pdf.new_page()
    pdf.title("행사일정표")
    pdf.line(f"행사명: {EVENT_0731}   행사 기간: 2026. 10. 16.~10. 18.(3일간)")
    pdf.line("1일차 2026. 10. 16.", bold=True)
    pdf.table([["시간", "프로그램", "장소"],
               ["13:00~14:00", "개회 및 안전 안내", "잔디광장 무대"],
               ["14:00~16:00", "가을 걷기", "공원 둘레길"],
               ["18:00~19:00", "어울림 마당", "잔디광장"]], SCHEDULE_COLS)
    pdf.line("2일차 2026. 10. 17.", bold=True)
    pdf.table([["시간", "프로그램", "장소"],
               ["10:00~12:00", "전통 놀이 체험", "체험 마당"],
               ["14:00~15:00", "장기 자랑 준비", "잔디광장 무대"]], SCHEDULE_COLS)
    pdf.new_page()
    pdf.title("행사일정표(2쪽)")
    pdf.line("2일차 야간 프로그램", bold=True)
    pdf.table([["시간", "프로그램", "장소"],
               ["20:00~21:00", "불빛 공연", "잔디광장 무대"]], SCHEDULE_COLS)
    pdf.line("야간 프로그램 안전 배치(스캔본 첨부)", bold=True)
    pdf.scanned_table_image([["구분", "인원", "비고"], ["운영요원", "2명", "출입 통제"], ["조명", "유도등", "계단 구간"]])
    pdf.line("3일차 2026. 10. 18.", bold=True)
    pdf.table([["시간", "프로그램", "장소"],
               ["10:00~11:00", "시민 장기 자랑", "잔디광장 무대"],
               ["11:00~12:00", "정리 및 폐회", "잔디광장 무대"]], SCHEDULE_COLS)
    pdf.save(path)


def schedule_0802(path: Path) -> None:
    pdf = Pdf()
    pdf.new_page()
    pdf.title("행사일정표")
    pdf.line(f"행사명: {EVENT_0802}   행사 기간: 2026. 11. 7.~11. 8.(2일간)")
    pdf.line("1일차 2026. 11. 7.", bold=True)
    pdf.table([["시간", "프로그램", "장소"],
               ["10:00~10:30", "개회 및 안전 안내", "강변광장 무대"],
               ["10:30~12:30", "마을 합창 무대", "강변광장 무대"]], SCHEDULE_COLS)
    pdf.line("2일차 2026. 11. 8.", bold=True)
    pdf.table([["시간", "프로그램", "장소"],
               ["14:00~16:00", "악기 체험 마당", "강변광장"],
               ["16:00~16:30", "정리 및 폐회", "강변광장 무대"]], SCHEDULE_COLS)
    pdf.save(path)


def staffing(path: Path, basis: int, staff: int, rows: list[list[str]], event: str = EVENT_0731,
             safety_staff: int = 1, contact: str = "010-2345-6789") -> None:
    pdf = Pdf()
    pdf.new_page()
    pdf.title("운영요원 배치표")
    pdf.line(f"행사명: {event}")
    pdf.line(f"참가 인원 {basis}명 기준 · 운영요원 {staff}명 · 안전요원 {safety_staff}명")
    pdf.table([["성명", "역할", "이수 교육"], *rows], [110, 150, 190])
    pdf.line(f"현장 책임자 연락처: {contact}")
    pdf.save(path)


def insurance(path: Path, end: str, person_limit: str = "1억 원", org: str = ORG_0731, event: str = EVENT_0731,
              policy_no: str = "HM-2026-10016", start: str = "2026. 9. 1.") -> None:
    pdf = Pdf()
    pdf.new_page()
    pdf.title("배상책임보험 가입증명서")
    pdf.line(f"계약자: {org}")
    pdf.line(f"증권번호: {policy_no}")
    pdf.line(f"피보험자: {event} 참가 시민 및 운영요원")
    pdf.line(f"보장 기간: {start}~{end}")
    pdf.table([["담보", "보장 금액"],
               ["대인 배상(1인당)", person_limit],
               ["상해 의료비", "500만 원"]], [200, 200])
    pdf.line("위 내용과 같이 보험에 가입하였음을 증명합니다.")
    pdf.line(f"가상손해보험(주) 발급 · {start}")
    pdf.save(path)


def qualification(path: Path, rows: list[list[str]]) -> None:
    pdf = Pdf()
    pdf.new_page()
    pdf.title("교육 이수 확인서")
    pdf.table([["성명", "이수 교육", "이수 번호"],
               *[[name, course, f"가상-2026-{n:04d}"] for n, (name, _role, course) in enumerate(rows, 1)]],
              [110, 170, 170])
    pdf.line("발급 기관: 가상안전교육원")
    pdf.save(path)


STAFF_ROWS_4 = [["최하늘", "총괄 운영요원", "응급처치 교육 이수"],
                ["정가람", "프로그램 운영요원", "안전관리 교육 이수"],
                ["한별", "프로그램 운영요원", "안전관리 교육 이수"],
                ["윤보라", "안내 운영요원", "행사 안전 교육 이수"]]
STAFF_ROWS_0802 = [["강나루", "총괄 운영요원", "응급처치 교육 이수"],
                   ["서다온", "프로그램 운영요원", "안전관리 교육 이수"],
                   ["문예린", "안내 운영요원", "행사 안전 교육 이수"]]


def _zip(folder: Path, zip_path: Path) -> None:
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in sorted(folder.rglob("*")):
            if p.is_file():
                zf.write(p, p.relative_to(folder.parent).as_posix())


OUTPUT_NAMES = ("제출서류_2026-0731.zip", "제출서류_2026-0802.zip", "추가제출_2026-0731.zip", "제출서류_묶음.zip")
CASE_FOLDERS = ("2026-0731_한마음가을축제", "2026-0802_주말마을음악회", "추가제출_2026-0731_한마음가을축제")


def build(out: Path = OUT) -> dict[str, Path]:
    # remove only this script's own outputs: samples/out/eval (make_eval_set) stays
    work = out / "_work"
    if work.exists():
        shutil.rmtree(work)
    for name in OUTPUT_NAMES:
        (out / name).unlink(missing_ok=True)
    c1, c2, sup = (work / name for name in CASE_FOLDERS)
    for d in (c1, c2, sup):
        d.mkdir(parents=True)

    kordoc_bridge.generate_hwpx(APPLICATION_0731, c1 / "사용신청서.hwpx", preset="기안문", extra=["--no-end-mark"])
    kordoc_bridge.generate_hwpx(PLAN_0731, c1 / "행사계획서.hwpx", preset="계획서")
    schedule_0731(c1 / "행사일정표.pdf")
    staffing(c1 / "운영요원배치표.pdf", basis=150, staff=4, rows=STAFF_ROWS_4)
    insurance(c1 / "보험가입증명서.pdf", end="10. 17.")
    # 교육 이수 확인서 intentionally missing

    kordoc_bridge.generate_hwpx(APPLICATION_0802, c2 / "사용신청서.hwpx", preset="기안문", extra=["--no-end-mark"])
    kordoc_bridge.generate_hwpx(PLAN_0802, c2 / "행사계획서.hwpx", preset="계획서")
    schedule_0802(c2 / "행사일정표.pdf")
    staffing(c2 / "운영요원배치표.pdf", basis=120, staff=3, rows=STAFF_ROWS_0802, event=EVENT_0802,
             contact="010-3456-7890")
    qualification(c2 / "교육이수확인서.pdf", STAFF_ROWS_0802)
    insurance(c2 / "보험가입증명서.pdf", end="11. 30.", org=ORG_0802, event=EVENT_0802, policy_no="MU-2026-11007",
              start="2026. 10. 1.")

    staffing(sup / "운영요원배치표_수정.pdf", basis=180, staff=4, rows=STAFF_ROWS_4)
    insurance(sup / "보험가입증명서_수정.pdf", end="10. 18.")
    qualification(sup / "교육이수확인서.pdf", STAFF_ROWS_4)

    outputs = {
        "case_0731": out / "제출서류_2026-0731.zip",
        "case_0802": out / "제출서류_2026-0802.zip",
        "supplement_0731": out / "추가제출_2026-0731.zip",
        "both": out / "제출서류_묶음.zip",
    }
    _zip(c1, outputs["case_0731"])
    _zip(c2, outputs["case_0802"])
    _zip(sup, outputs["supplement_0731"])
    with zipfile.ZipFile(outputs["both"], "w", zipfile.ZIP_DEFLATED) as zf:
        for folder in (c1, c2):
            for f in sorted(folder.rglob("*")):
                zf.write(f, f.relative_to(work).as_posix())
    return outputs


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    for k, v in build().items():
        print(f"{k}: {v}")
    from samples import make_fixtures  # the fifth bundle: the edge shapes (scan, photo, merged file, old .hwp)

    print(f"edge: {make_fixtures.build()}")
