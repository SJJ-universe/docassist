"""Build FICTIONAL edge-case submissions for tests: scans, a phone photo, a merged PDF, a legacy .hwp.

Everything here is invented (가상 사례), like samples/make_samples.py, and uses the same tools: PyMuPDF for
PDFs, scanned pages and the photo (samples only, never bundled), kordoc for HWPX. The legacy HWP 5.0 file is
written here: records compressed with zlib inside an OLE container made by the `cfb` library that comes with
the vendored kordoc (vendor/kordoc/node_modules/cfb, Apache-2.0), run through the offline-guarded node.

One zip, one fictional case per folder (case numbers 2026-7101.. are a fictional test range):
  2026-7101  행사계획서 + 배상책임보험 가입증명서 as a SCAN (image-only PDF)      -> C-02/C-03 held: OCR values
  2026-7102  the same + 사용신청서.hwp (legacy HWP 5.0) that types the same
             insurance period and amount                                   -> typed copy clears the guard
  2026-7103  행사계획서 + a PHONE PHOTO (JPEG) of the insurance certificate  -> C-02/C-03 held
  2026-7104  one MERGED PDF: 사용신청서 + 행사계획서 + 보험 가입증명서 pages     -> detected and flagged
  2026-7105  행사계획서 stating 행사 유형 «일반단체 · 실내형»                  -> outside the criteria table
  2026-7106  행사계획서 that states no 행사 유형                               -> scope unknown

    python -m samples.make_fixtures            # writes samples/out/fixtures/가상_예외서류.zip
"""

from __future__ import annotations

import base64
import json
import shutil
import struct
import subprocess
import sys
import zipfile
import zlib
from pathlib import Path

import fitz  # PyMuPDF: samples only (AGPL), never bundled into the product

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "out" / "fixtures"
sys.path.insert(0, str(ROOT.parent))

from docassist import kordoc_bridge  # noqa: E402
from docassist.config import APP_ROOT  # noqa: E402
from samples.make_samples import PLAN_0731, Pdf  # noqa: E402

BUNDLE_NAME = "가상_예외서류.zip"
CASES = {
    "scan": "2026-7101_스캔보험",
    "scan_typed": "2026-7102_스캔보험_입력본",
    "photo": "2026-7103_사진보험",
    "merged": "2026-7104_합본",
    "indoor": "2026-7105_실내형",
    "no_type": "2026-7106_유형없음",
}

# The insurance certificate of case 2026-0731 (covers 9. 1.~10. 17.; the event is 10. 16.~18.)
INSURANCE_END = "10. 17."
PERSON_LIMIT = "1억 원"


def insurance_page(pdf: Pdf) -> None:
    pdf.new_page()
    pdf.title("배상책임보험 가입증명서")
    pdf.line("계약자: 가상한마음시민회")
    pdf.line("피보험자: 한마음 가을 축제 참가 시민 및 운영요원")
    pdf.line(f"보장 기간: 2026. 9. 1.~{INSURANCE_END}")
    pdf.table([["담보", "보장 금액"], ["대인 배상(1인당)", PERSON_LIMIT], ["상해 의료비", "500만 원"]], [200, 200])
    pdf.line("위 내용과 같이 보험에 가입하였음을 증명합니다.")
    pdf.line("가상손해보험(주) 발급 · 2026. 9. 1.")


def scanned_insurance(path: Path, dpi: int = 110) -> None:
    """The certificate as a scanned page: one image, no text layer and no fonts."""
    src = Pdf()
    insurance_page(src)
    pix = src.doc[0].get_pixmap(dpi=dpi)
    out = fitz.open()
    page = out.new_page(width=595, height=842)
    page.insert_image(page.rect, pixmap=pix)
    out.set_metadata({"author": "가상 사례", "creationDate": "D:20261001090000", "modDate": "D:20261001090000"})
    path.parent.mkdir(parents=True, exist_ok=True)
    out.save(path, garbage=4, deflate=True)
    out.close()


def phone_photo(path: Path) -> None:
    """The certificate photographed on a desk: slightly turned, grey surround, JPEG compression."""
    src = Pdf()
    insurance_page(src)
    pix = src.doc[0].get_pixmap(matrix=fitz.Matrix(1.6, 1.6).prerotate(2.0))
    desk = fitz.open()
    page = desk.new_page(width=pix.width + 120, height=pix.height + 160)
    page.draw_rect(page.rect, color=None, fill=(0.55, 0.53, 0.5))
    page.insert_image(fitz.Rect(60, 80, 60 + pix.width, 80 + pix.height), pixmap=pix)
    path.parent.mkdir(parents=True, exist_ok=True)
    page.get_pixmap(dpi=72).save(path, jpg_quality=72)
    desk.close()


def merged_pdf(path: Path) -> None:
    """Three submitted documents scanned or saved into one PDF, each starting on its own page."""
    pdf = Pdf()
    pdf.new_page()
    pdf.title("공공시설 행사 사용 신청서")
    pdf.table([["항목", "내용"], ["신청 구분", "신규 신청"], ["기관명", "가상한빛걷기모임"], ["행사명", "한빛 걷기 축제"],
               ["행사 유형", "일반단체 · 야외형"], ["참가 인원", "90명"],
               ["행사 기간", "2026. 11. 10.~11. 12.(3일간)"]], [130, 320])
    pdf.new_page()
    pdf.title("행사계획서")
    pdf.line("행사명: 한빛 걷기 축제")
    pdf.line("참가 인원: 90명")
    pdf.line("행사 기간: 2026. 11. 10.~11. 12.(3일간)")
    insurance_page(pdf)
    pdf.save(path)


# ---- legacy HWP 5.0 ---------------------------------------------------------------------------

HWPTAG_DOCUMENT_PROPERTIES, HWPTAG_ID_MAPPINGS = 16, 17
HWPTAG_PARA_HEADER, HWPTAG_PARA_TEXT, HWPTAG_PARA_CHAR_SHAPE = 66, 67, 68


def _record(tag: int, level: int, data: bytes) -> bytes:
    if len(data) < 0xFFF:
        return struct.pack("<I", tag | (level << 10) | (len(data) << 20)) + data
    return struct.pack("<II", tag | (level << 10) | (0xFFF << 20), len(data)) + data


def _paragraph(text: str) -> bytes:
    chars = len(text) + 1  # the paragraph ends with CR (0x000D)
    header = struct.pack("<IIHBBHHHIH", chars | (1 << 31), 0, 0, 0, 0, 1, 0, 1, 0, 0)
    return (_record(HWPTAG_PARA_HEADER, 0, header) + _record(HWPTAG_PARA_TEXT, 1, (text + "\r").encode("utf-16-le"))
            + _record(HWPTAG_PARA_CHAR_SHAPE, 1, struct.pack("<II", 0, 0)))


def _deflate(raw: bytes) -> bytes:
    c = zlib.compressobj(9, zlib.DEFLATED, -15)  # HWP streams are raw deflate
    return c.compress(raw) + c.flush()


_CFB_WRITE = r"""
const CFB = require(process.argv[1]);
let input = '';
process.stdin.setEncoding('utf8');
process.stdin.on('data', (d) => { input += d; });
process.stdin.on('end', () => {
  const spec = JSON.parse(input);
  const cfb = CFB.utils.cfb_new();
  for (const [name, b64] of Object.entries(spec.streams)) CFB.utils.cfb_add(cfb, name, Buffer.from(b64, 'base64'));
  require('fs').writeFileSync(spec.out, CFB.write(cfb, {type: 'buffer'}));
});
"""


def legacy_hwp(path: Path, paragraphs: list[str]) -> None:
    """A minimal HWP 5.0 document (typed text paragraphs, compressed) as written by older 한/글 versions."""
    header = bytearray(256)
    header[:17] = b"HWP Document File"
    header[32:36] = bytes([0, 3, 0, 5])            # version 5.an earlier revision
    header[36:40] = struct.pack("<I", 1)            # flags: compressed
    docinfo = (_record(HWPTAG_DOCUMENT_PROPERTIES, 0, struct.pack("<7H3I", 1, 1, 1, 1, 1, 1, 1, 0, 0, 0))
               + _record(HWPTAG_ID_MAPPINGS, 0, bytes(72)))
    section = b"".join(_paragraph(p) for p in paragraphs)
    spec = {"out": str(path), "streams": {
        "/FileHeader": base64.b64encode(bytes(header)).decode(),
        "/DocInfo": base64.b64encode(_deflate(docinfo)).decode(),
        "/BodyText/Section0": base64.b64encode(_deflate(section)).decode(),
    }}
    cfb = APP_ROOT / "vendor" / "kordoc" / "node_modules" / "cfb"
    if not cfb.is_dir():
        raise RuntimeError(f"cfb library not found at {cfb}: run npm install in vendor/kordoc")
    path.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(kordoc_bridge.node_command(["-e", _CFB_WRITE, str(cfb)]), input=json.dumps(spec),
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
                          env=kordoc_bridge._env())  # noqa: SLF001 - same offline environment as kordoc
    if proc.returncode != 0 or not path.is_file():
        raise RuntimeError(f"HWP writer failed: {proc.stderr[-400:]}")


APPLICATION_HWP = [
    "공공시설 행사 사용 신청서",
    "신청 구분: 변경 신청",
    "기관명: 가상한마음시민회",
    "행사명: 한마음 가을 축제",
    "행사 유형: 일반단체 · 야외형",
    "참가 대상: 시민 누구나",
    "참가 인원: 180명",
    "행사 기간: 2026. 10. 16.~10. 18.(3일간)",
    "행사 장소: 가상시 중앙공원 잔디광장",
    "보험 가입 여부: 가입",
    f"보장 기간: 2026. 9. 1.~{INSURANCE_END}",
    f"대인 배상(1인당): {PERSON_LIMIT}",
]


TYPE_0731 = "일반단체 · 야외형"


def _plan(path: Path, event_type: str | None) -> None:
    md = PLAN_0731
    if event_type is None:
        md = md.replace("- 행사 유형: " + TYPE_0731 + chr(10), "")
    elif event_type != TYPE_0731:
        md = md.replace(TYPE_0731, event_type)
    assert (md != PLAN_0731) == (event_type != TYPE_0731)
    kordoc_bridge.generate_hwpx(md, path, preset="계획서")


def build(out: Path = OUT) -> Path:
    """Write the fixture zip (one folder per case). Returns its path."""
    work = out / "_work"
    if work.exists():
        shutil.rmtree(work)
    folders = {k: work / v for k, v in CASES.items()}
    for f in folders.values():
        f.mkdir(parents=True)
    _plan(folders["scan"] / "행사계획서.hwpx", TYPE_0731)
    for k in ("scan_typed", "photo"):
        shutil.copyfile(folders["scan"] / "행사계획서.hwpx", folders[k] / "행사계획서.hwpx")
    scanned_insurance(folders["scan"] / "보험가입증명서.pdf")
    shutil.copyfile(folders["scan"] / "보험가입증명서.pdf", folders["scan_typed"] / "보험가입증명서.pdf")
    legacy_hwp(folders["scan_typed"] / "사용신청서.hwp", APPLICATION_HWP)
    phone_photo(folders["photo"] / "보험증명_사진.jpg")
    merged_pdf(folders["merged"] / "제출서류_합본.pdf")
    _plan(folders["indoor"] / "행사계획서.hwpx", "일반단체 · 실내형")
    _plan(folders["no_type"] / "행사계획서.hwpx", None)
    zip_path = out / BUNDLE_NAME
    zip_path.unlink(missing_ok=True)
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in sorted(work.rglob("*")):
            if p.is_file():
                zf.write(p, p.relative_to(work).as_posix())
    shutil.rmtree(work)
    return zip_path


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    print(build())
