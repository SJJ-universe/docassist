"""Build a FICTIONAL standards document for the criteria-pack tests and demos.

«거리형 행사 사용 검토 기준(가상)» is not a real standard: every article, number and paper in it
is invented for development. It is written three ways, as an institution might hold its standards:

  거리형_확인기준_가상.hwpx   a criteria table (영역 | 근거 | 확인 항목 | 확인 방법 | 제출 서류), numbered clauses under
                             «제8조(안전·보험 기준)», and a revision table without an item column
  거리형_확인기준_가상.pdf    the same text as a PDF with a text layer
  거리형_확인기준_서식.xlsx   the criteria screen's spreadsheet template, filled in (deterministic reading)

    python -m samples.make_standards            # writes samples/out/standards/*
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "out" / "standards"
sys.path.insert(0, str(ROOT.parent))

from docassist import criteria_pack, kordoc_bridge  # noqa: E402

TITLE = "거리형 행사 사용 검토 기준(가상)"
NOTE = "이 문서는 개발 시험용 가상 기준입니다. 실제 검토 기준이 아닙니다."

# the criteria table: the second row leaves its area empty (a merged area cell carries down)
TABLE = [
    ["영역", "근거", "확인 항목", "확인 방법", "제출 서류"],
    ["행사 내용", "제5조 1항", "행진 경로와 구간별 일정을 수립할 것", "내용 확인", "행사일정표"],
    ["", "제5조 2항", "참가 대상이 일반 시민일 것", "내용 확인", "행사계획서"],
    ["운영 인력", "제7조 1항", "참가자 50명당 운영요원 1명 이상을 배치할 것", "숫자 확인", "운영요원 배치표"],
    ["장소·안전", "제9조 1항", "배상책임보험 가입증명서를 제출할 것", "서류 확인", "배상책임보험 가입증명서"],
]
ARTICLE = "제8조(안전·보험 기준)"
CLAUSES = [
    "① 행사 전 참가자 전원에게 안전교육을 실시하여야 한다.",
    "② 대인 배상은 1인당 1억 원 이상이어야 한다.",
    "③ 입주민 동의서 사본을 제출하여야 한다.",
    "④ 1일 행진 거리는 2킬로미터 이내로 할 것.",
]
HISTORY = [["개정 일자", "내용"], ["2026. 1. 2.", "가상 기준 제정"]]

# the filled spreadsheet template (criteria_pack.TEMPLATE_HEADER)
TEMPLATE_ROWS = [
    ["행사 내용", "제5조 1항", "행진 경로와 구간 일정", "내용 있음", "행진 경로, 구간 일정", "", "행사일정표"],
    ["운영 인력", "제7조 1항", "참가 인원 대비 운영요원 배치", "숫자 기준", "운영요원 / 참가 인원", "50명당 1명", "운영요원 배치표"],
    ["장소·안전", "제9조 1항", "배상책임보험 가입증명서 제출", "서류 있음", "", "", "배상책임보험 가입증명서"],
    ["", "제8조 2항", "대인 배상 금액", "숫자 기준", "대인 배상", "1억 원 이상", "배상책임보험 가입증명서"],
    ["", "제8조 1항", "행사 전 안전교육", "내용 있음", "안전교육, 안전 교육", "", "행사계획서"],
    ["", "제8조 3항", "입주민 동의서 제출", "서류 있음", "", "", "입주민 동의서"],
    ["", "제8조 4항", "하루 행진 거리 관리", "AI 판단", "행진 거리, 킬로미터", "", "행사계획서"],
]


def _markdown() -> str:
    def table(rows: list[list[str]]) -> str:
        head, *body = rows
        lines = ["| " + " | ".join(head) + " |", "| " + " | ".join("---" for _ in head) + " |"]
        lines += ["| " + " | ".join(c or " " for c in r) + " |" for r in body]
        return "\n".join(lines)

    return "\n\n".join([
        f"# {TITLE}", f"> {NOTE}", "## 1. 확인 항목표", table(TABLE), "## 2. 세부 기준", f"### {ARTICLE}",
        *CLAUSES, "## 3. 개정 이력", table(HISTORY),
    ]) + "\n"


def hwpx(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    kordoc_bridge.generate_hwpx(_markdown(), path, preset="보고서")
    return path


def pdf(path: Path) -> Path:
    import fitz  # PyMuPDF: samples only, never bundled

    from samples.make_samples import Pdf

    doc = Pdf()

    def table(rows: list[list[str]], widths: list[float]) -> None:
        h = 22
        for r_i, r in enumerate(rows):
            x = 60.0
            for c_i, cell in enumerate(r):
                doc.page.draw_rect(fitz.Rect(x, doc.y, x + widths[c_i], doc.y + h), color=(0, 0, 0), width=0.6)
                doc.page.insert_text((x + 4, doc.y + 14), cell, fontname="mgb" if r_i == 0 else "mg", fontsize=8)
                x += widths[c_i]
            doc.y += h
        doc.y += 14

    doc.new_page()
    doc.title(TITLE)
    doc.line(NOTE, size=9)
    doc.line("1. 확인 항목표", bold=True)
    table(TABLE, [64, 52, 196, 54, 110])
    doc.line("2. 세부 기준", bold=True)
    doc.line(ARTICLE, bold=True)
    for c in CLAUSES:
        doc.line(c)
    doc.line("3. 개정 이력", bold=True)
    table(HISTORY, [120, 200])
    doc.save(path)
    return path


def xlsx(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    sheets = [criteria_pack.Sheet("확인 항목", [criteria_pack.TEMPLATE_HEADER, *TEMPLATE_ROWS],
                                  [16, 16, 36, 14, 26, 16, 26], True, {3: criteria_pack.TEMPLATE_METHODS}),
              criteria_pack.Sheet("작성 안내", criteria_pack.TEMPLATE_GUIDE, [120], False)]
    path.write_bytes(criteria_pack.write_xlsx(sheets))
    return path


def build(out: Path = OUT, with_pdf: bool = True) -> dict[str, Path]:
    out.mkdir(parents=True, exist_ok=True)
    got = {"hwpx": hwpx(out / "거리형_확인기준_가상.hwpx"), "xlsx": xlsx(out / "거리형_확인기준_서식.xlsx")}
    if with_pdf:
        got["pdf"] = pdf(out / "거리형_확인기준_가상.pdf")
    return got


if __name__ == "__main__":
    for k, p in build().items():
        print(k, p)
