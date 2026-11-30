"""Make the kordoc OCR fixtures of the tests (tests/fixtures/kordoc_ocr/*.json). Development only; the app never runs it.

    python tools/make_ocr_fixtures.py [--out tests/fixtures/kordoc_ocr] [--keep DIR]

Builds fictional scanned PDFs (text rendered to images, no text layer in the scanned parts) in the shapes OCR
placement must survive: whole pages turned 90 and 180 degrees, a sideways image, two columns, a table, and typed
pages with a scanned region (a column, a table, a region on a turned page). Each is run through the SAME kordoc call
the app uses (kordoc_bridge.parse_args: --format json --ocr-lines) and the JSON is saved without the image bytes, with
a `_fixture` stamp: the kordoc version of the vendored package that made it, the app's flags, and the SHA-256 of the
fictional PDF (pinned-engine provenance; tests/test_d12e_kordoc_ocr.py checks the stamp against the vendored
kordoc and kordoc_bridge.parse_args). also «mixed_regions»: a typed page where kordoc OCRs one large
scanned region and leaves a small one unread (I-6). tests/test_d12e_kordoc_ocr.py reads them: OCR text must carry
OCR provenance, typed text must stay typed. Needs PyMuPDF (fitz), the bundled kordoc and its OCR models (offline: the
models already in kordoc's cache). Fictional data.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import fitz  # noqa: E402  (PyMuPDF: development only)

from docassist import kordoc_bridge  # noqa: E402

FONT = "C:/Windows/Fonts/malgun.ttf"
A4 = (595, 842)

NIGHT = ["야간 프로그램 안전 배치", "불빛 공연 20:00~21:00", "운영요원 2명 · 안전요원 1명", "조명 유도등 · 계단 구간 통제"]
LEFT = ["1일차 13:00 개회 및 안전 안내", "1일차 15:00 체험 마당", "1일차 18:00 저녁 식사"]
RIGHT = ["2일차 09:00 공원 걷기", "2일차 13:00 시민 장기 자랑", "2일차 20:00 불빛 공연"]
TYPED_PAGE = ["가상 야외형 행사계획서(가상 사례)", "1. 행사 개요: 가상한마음시민회 3일간 가을 축제",
              "2. 참가 대상: 시민 누구나 60명, 현장 책임자 2명", "3. 운영 일정: 1일차 개회, 2일차 걷기, 3일차 폐회",
              "4. 시설물 설치: 무대 1동, 천막 6동, 철거 22:00",
              "5. 안전 관리: 행사 전 안전 교육, 비상 연락망 운영, 응급 조치 담당 지정"]
SMALL = ["야간 20:00 불빛 공연"]
TABLE = [["구분", "인원", "비고"], ["운영요원", "2명", "출입 통제"], ["안전요원", "1명", "계단 구간"],
         ["조명", "유도등", "야간 동선"]]


def _text_image(lines: list[str], width: float = 420, size: float = 14, dpi: int = 150, rotate: int = 0) -> fitz.Pixmap:
    """Fictional text rendered to an image (a «scan»: pixels only, no text layer)."""
    tmp = fitz.open()
    height = len(lines) * size * 1.9 + 16
    p = tmp.new_page(width=width, height=height)
    p.insert_font(fontname="mg", fontfile=FONT)
    for i, ln in enumerate(lines):
        p.insert_text((10, 12 + size + i * size * 1.9), ln, fontname="mg", fontsize=size)
    pix = p.get_pixmap(dpi=dpi)
    if rotate:
        tmp2 = fitz.open()
        q = tmp2.new_page(width=pix.width, height=pix.height)
        q.insert_image(q.rect, pixmap=pix, rotate=rotate)
        pix = q.get_pixmap(dpi=72)
        tmp2.close()
    tmp.close()
    return pix


def _table_image(rows: list[list[str]], col: float = 130, dpi: int = 150) -> fitz.Pixmap:
    tmp = fitz.open()
    p = tmp.new_page(width=col * len(rows[0]) + 8, height=26 * len(rows) + 8)
    p.insert_font(fontname="mg", fontfile=FONT)
    y = 4
    for r in rows:
        x = 4
        for cell in r:
            p.draw_rect(fitz.Rect(x, y, x + col, y + 26), color=(0.2, 0.2, 0.2), width=0.8)
            p.insert_text((x + 6, y + 18), cell, fontname="mg", fontsize=12)
            x += col
        y += 26
    pix = p.get_pixmap(dpi=dpi)
    tmp.close()
    return pix


def _typed(page: fitz.Page, x: float, y: float, lines: list[str], size: float = 12) -> float:
    page.insert_font(fontname="mg", fontfile=FONT)
    for ln in lines:
        page.insert_text((x, y), ln, fontname="mg", fontsize=size)
        y += size * 1.8
    return y


def _place(page: fitz.Page, pix: fitz.Pixmap, x: float, y: float, width: float) -> None:
    h = width * pix.height / pix.width
    page.insert_image(fitz.Rect(x, y, x + width, y + h), pixmap=pix)


def build(folder: Path) -> dict[str, Path]:
    out: dict[str, Path] = {}

    def save(name: str, doc: fitz.Document) -> None:
        p = folder / f"{name}.pdf"
        doc.save(p, garbage=4, deflate=True)
        doc.close()
        out[name] = p

    for name, rot in (("scan_rot90", 90), ("scan_rot180", 180)):  # a whole scanned page, turned by the viewer
        d = fitz.open()
        pg = d.new_page(width=A4[0], height=A4[1])
        _place(pg, _text_image(NIGHT + LEFT), 60, 80, 470)
        pg.set_rotation(rot)
        save(name, d)
    d = fitz.open()  # the scan itself lies sideways on an upright page
    pg = d.new_page(width=A4[0], height=A4[1])
    _place(pg, _text_image(NIGHT, rotate=90), 200, 80, 180)
    save("scan_sideways", d)
    d = fitz.open()  # a whole scanned page in two columns
    pg = d.new_page(width=A4[0], height=A4[1])
    _place(pg, _text_image(LEFT, width=250), 40, 80, 250)
    _place(pg, _text_image(RIGHT, width=250), 310, 80, 250)
    save("scan_two_column", d)
    d = fitz.open()  # typed left column, scanned right column
    pg = d.new_page(width=A4[0], height=A4[1])
    _typed(pg, 40, 100, LEFT, 11)
    _place(pg, _text_image(RIGHT, width=250), 310, 80, 250)
    save("mixed_two_column", d)
    d = fitz.open()  # a typed heading and a scanned table (as the evaluation set's night-safety scans)
    pg = d.new_page(width=A4[0], height=A4[1])
    y = _typed(pg, 60, 90, ["야간 프로그램 안전 계획", "아래 표는 스캔본 첨부"], 12)
    _place(pg, _table_image(TABLE), 60, y + 10, 400)
    save("mixed_table", d)
    d = fitz.open()  # a whole scanned table
    pg = d.new_page(width=A4[0], height=A4[1])
    _place(pg, _table_image(TABLE), 60, 80, 470)
    save("scan_table", d)
    d = fitz.open()  # a typed page with a scanned region, turned by the viewer (kordoc reads no region there)
    pg = d.new_page(width=A4[0], height=A4[1])
    y = _typed(pg, 60, 90, ["야간 프로그램 안전 계획"], 12)
    _place(pg, _text_image(NIGHT), 60, y + 10, 420)
    pg.set_rotation(90)
    save("mixed_rot90", d)
    d = fitz.open()  # typed throughout, one large scanned table (OCR'd as a region) and one small scanned line (not)
    pg = d.new_page(width=A4[0], height=A4[1])
    y = _typed(pg, 50, 70, TYPED_PAGE, 11)
    _place(pg, _table_image(TABLE), 50, y + 10, 400)            # about 13% of the page: kordoc reads this region
    _place(pg, _text_image(SMALL, width=300, size=13), 50, 700, 170)   # about 2.6%: neither read nor reported
    save("mixed_regions", d)
    return out


def _version() -> str:
    pkg = ROOT / "vendor" / "kordoc" / "node_modules" / "kordoc" / "package.json"
    return json.loads(pkg.read_text(encoding="utf-8"))["version"]


def run(pdfs: dict[str, Path], out_dir: Path) -> dict[str, dict]:
    """The app's kordoc call on the files; the JSON results without image bytes, by fixture name."""
    results: dict[str, dict] = {}
    with tempfile.TemporaryDirectory(prefix="da_ocrfix_") as tmp:
        staged, names = [], {}
        for i, (name, p) in enumerate(sorted(pdfs.items())):
            dst = Path(tmp) / "in" / f"f{i:04d}.pdf"
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(p, dst)
            staged.append(dst)
            names[dst.stem] = name
        outdir = Path(tmp) / "out"
        outdir.mkdir()
        proc = kordoc_bridge.run_cli(kordoc_bridge.parse_args(staged, outdir), timeout=900)
        if proc.returncode != 0:
            print(proc.stderr[-2000:], file=sys.stderr)
        flags = [a for a in kordoc_bridge.parse_args([], Path("OUT")) if a != "OUT"]  # the app's call without paths
        for stem, name in names.items():
            data = json.loads((outdir / f"{stem}.json").read_text(encoding="utf-8"))
            data.pop("images", None)  # image bytes: not needed, and large
            data.pop("pages", None)
            data["_fixture"] = {"kordoc": _version(), "flags": flags,
                                "pdf_sha256": hashlib.sha256(pdfs[name].read_bytes()).hexdigest()}
            results[name] = data
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, data in results.items():
        (out_dir / f"{name}.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    return results


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", default=str(ROOT / "tests" / "fixtures" / "kordoc_ocr"))
    ap.add_argument("--keep", help="keep the generated PDFs in this folder")
    a = ap.parse_args()
    with tempfile.TemporaryDirectory(prefix="da_ocrpdf_") as tmp:
        folder = Path(a.keep) if a.keep else Path(tmp)
        folder.mkdir(parents=True, exist_ok=True)
        results = run(build(folder), Path(a.out))
    for name, data in sorted(results.items()):
        lines = sum(len(p.get("lines") or []) for p in data.get("ocrLines") or [])
        codes = sorted({w.get("code") for w in data.get("warnings") or []})
        print(f"{name:18} blocks={len(data.get('blocks') or []):3} ocr_lines={lines:3} warnings={codes}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
