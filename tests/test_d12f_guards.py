"""D12 review fixes, round 6, code guards. Each test reproduces a finding of the adversarial confirmation
reviews of the code (reviewer A 2, 3 and residual 3; reviewer B, 3, 5, 6 and residuals 1-2; probes u1, u1k, u2, v1)
and checks a nearby case it must not break. Fictional data only.

  I-2  HWPX picture size: `sz` first, then `curSz`, then `orgSz`; only positive values below 2**31; else unknown
  I-3  no implicit supersession of a document with any unread state; the stem strips only explicit revision words
  I-4  insurance identity keeps identifier punctuation (fold only spacing and company forms)
  I-6  a picture on a page kordoc OCR'd only in regions marks the page; model holds use every unread marker
  I-7  logos and seals do not hold documents: small by pixels, or repeated on every page
  I-9  group words stand alone («개인» never inside «개인정보»)
"""

from __future__ import annotations

import base64
import json
import math
import struct
import zipfile
from pathlib import Path

import pytest

from docassist import extract, judge, kordoc_bridge, llm, pipeline, rules, store

from .d12b_util import add_doc, by_item, use_table
from .test_d12e_guards import DAY, HWP_DAY, QUALITY_2, _unread_case
from .test_s2a_llm import FakeLLM, offline_client

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def _no_model(monkeypatch):
    monkeypatch.setattr(llm, "_override", offline_client())


def _extract_and_judge(cid: str) -> dict[str, dict]:
    store.replace_fields(cid, [v.to_dict() for v in extract.extract_case(cid)])
    judge.run_case(cid)
    return by_item(cid)


def _png(w: int, h: int) -> bytes:
    """A fictional white PNG of w x h pixels."""
    import zlib

    raw = b"".join(b"\x00" + b"\xff\xff\xff" * w for _ in range(h))

    def chunk(t: bytes, d: bytes) -> bytes:
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def _img(name: str, w: int, h: int) -> dict:
    return {"filename": name, "data": base64.b64encode(_png(w, h)).decode("ascii"), "mimeType": "image/png"}


# ---- I-2: HWPX picture size (reviewer B 2; probes u1, u1k) --------------------------------------------------------------

def _pic(cur: tuple[int, int] | None, sz: tuple[int, int] | None, org: tuple[int, int] | None = (42000, 28000),
         rel: str = "ABSOLUTE") -> str:
    parts = ['<hp:pic id="1">']
    if org:
        parts.append(f'<hp:orgSz width="{org[0]}" height="{org[1]}"/>')
    if cur:
        parts.append(f'<hp:curSz width="{cur[0]}" height="{cur[1]}"/>')
    parts.append('<hc:img binaryItemIDRef="image1"/>')
    if sz:
        parts.append(f'<hp:sz width="{sz[0]}" widthRelTo="{rel}" height="{sz[1]}" heightRelTo="{rel}" protect="0"/>')
    return "".join(parts) + "</hp:pic>"


@pytest.mark.parametrize("pic, size", [
    (_pic((0, 0), (42000, 28000)), (42000, 28000)),          # reviewer B 2: shown at its original size, curSz 0 x 0
    (_pic((21000, 14000), (42000, 28000)), (42000, 28000)),  # sz first, as kordoc reads it
    (_pic((21000, 14000), (50, 50), rel="PAPER"), (21000, 14000)),   # a relative sz is no HWPUNIT size
    (_pic((0, 0), None), (42000, 28000)),                    # only orgSz usable
    (_pic((0, 0), (0, 0), org=(0, 0)), None),                # no usable size: unknown
    (_pic((2**31, 10), None, org=None), None),               # out of range
    (_pic(None, None, org=None), None),
])
def test_the_displayed_size_is_read_like_kordoc(pic, size):
    assert kordoc_bridge.hwpx_size(pic) == size


def _package(path: Path, pic: str, png: bytes = b"fictional") -> Path:
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("mimetype", "application/hwp+zip")
        z.writestr("Contents/content.hpf", '<opf:package xmlns:opf="o"><opf:manifest>'
                   '<opf:item id="image1" href="BinData/image1.png" media-type="image/png"/></opf:manifest></opf:package>')
        z.writestr("Contents/section0.xml", '<hs:sec xmlns:hs="s" xmlns:hp="p" xmlns:hc="c"><hp:p><hp:run><hp:secPr>'
                   '<hp:pagePr width="59528" height="84188"/></hp:secPr></hp:run></hp:p>'
                   f'<hp:p><hp:run>{pic}</hp:run></hp:p></hs:sec>')
        z.writestr("BinData/image1.png", png)
    return path


IMAGES = {"images": [{"filename": "image_001.png", "source": "BinData/image1.png"}]}
HWPX_PICTURE = dict(fileType="hwpx", pageCount=1, blocks=[
    *HWP_DAY, {"type": "paragraph", "text": "저녁 일정은 아래 사진(스캔)과 같음", "pageNumber": 1},
    {"type": "image", "text": "image_001.png", "pageNumber": 1}])


@pytest.mark.parametrize("cur, sz, held", [
    ((0, 0), (42000, 28000), True),      # reviewer B 2 (u1): a photo of 23% of the page shown at its original size
    ((42000, 28000), (42000, 28000), True),
    ((0, 0), (5000, 5000), True),        # a logo-sized picture in the body: an earlier revision (J-6) holds it too (was not held)
])
def test_a_picture_shown_at_its_original_size_is_measured(home, tmp_path, cur, sz, held):
    """u1: curSz 0 x 0 measured 0% of the page, so «야간 프로그램 없음 · 해당 없음» stayed 충족 over a full photo. Since
    an earlier revision a picture in the body is never decoration (its place on the page is not known), whatever its size."""
    places = kordoc_bridge.hwpx_image_places(_package(tmp_path / "s.hwpx", _pic(cur, sz)), IMAGES)
    js, doc = _unread_case(HWPX_PICTURE, image_places=places)
    c05 = js["C-05"]
    assert (c05["verdict"], c05["guard"]) == (("defer", "scan") if held else ("met", None)), (places, c05["reason"])


TEMPLATE = ROOT / "vendor" / "kordoc" / "node_modules" / "kordoc" / "templates" / "간이기안문_서식.hwpx"


def _template_with_picture(path: Path, cur: tuple[int, int], png: bytes, sz: tuple[int, int] = (42000, 28000)) -> Path:
    """The vendored kordoc HWPX template with one injected picture (probe u1k), fictional content."""
    w, h = sz
    pic = (f'<hp:p id="9001" paraPrIDRef="0" styleIDRef="0" pageBreak="0" columnBreak="0" merged="0">'
           f'<hp:run charPrIDRef="0"><hp:pic id="1900000099" zOrder="1" numberingType="PICTURE" '
           f'textWrap="TOP_AND_BOTTOM" textFlow="BOTH_SIDES" lock="0" dropcapstyle="None" href="" groupLevel="0" '
           f'instid="99" reverse="0"><hp:offset x="0" y="0"/><hp:orgSz width="{w}" height="{h}"/>'
           f'<hp:curSz width="{cur[0]}" height="{cur[1]}"/><hp:flip horizontal="0" vertical="0"/>'
           f'<hp:rotationInfo angle="0" centerX="{w // 2}" centerY="{h // 2}" rotateimage="1"/>'
           f'<hp:imgRect><hc:pt0 x="0" y="0"/><hc:pt1 x="{w}" y="0"/><hc:pt2 x="{w}" y="{h}"/><hc:pt3 x="0" y="{h}"/>'
           f'</hp:imgRect><hp:imgClip left="0" right="{w}" top="0" bottom="{h}"/>'
           f'<hp:inMargin left="0" right="0" top="0" bottom="0"/><hp:imgDim dimwidth="{w}" dimheight="{h}"/>'
           f'<hc:img binaryItemIDRef="image1" bright="0" contrast="0" effect="REAL_PIC" alpha="0"/><hp:effects/>'
           f'<hp:sz width="{w}" widthRelTo="ABSOLUTE" height="{h}" heightRelTo="ABSOLUTE" protect="0"/>'
           f'<hp:pos treatAsChar="1" affectLSpacing="0" flowWithText="1" allowOverlap="0" holdAnchorAndSO="0" '
           f'vertRelTo="PARA" horzRelTo="PARA" vertAlign="TOP" horzAlign="LEFT" vertOffset="0" horzOffset="0"/>'
           f'<hp:outMargin left="0" right="0" top="0" bottom="0"/></hp:pic></hp:run></hp:p>')
    with zipfile.ZipFile(TEMPLATE) as src, zipfile.ZipFile(path, "w") as dst:
        for info in src.infolist():
            data = src.read(info.filename)
            if info.filename == "Contents/content.hpf":
                data = data.decode("utf-8").replace(
                    "</opf:manifest>", '<opf:item id="image1" href="BinData/image1.png" media-type="image/png" '
                                       'isEmbeded="1"/></opf:manifest>').encode("utf-8")
            elif info.filename == "Contents/section0.xml":
                data = data.decode("utf-8").replace("</hs:sec>", pic + "</hs:sec>").encode("utf-8")
            dst.writestr(info, data)
        dst.writestr("BinData/image1.png", png)
    return path


def test_the_pinned_kordoc_reads_a_picture_shown_at_its_original_size(tmp_path):
    """u1k: the real kordoc read of a fictional HWPX: a 400 x 300 px photo with curSz 0 x 0 (shown at its original
    size, sz 70% x 33% of A4) marks its page; the same file with curSz set does too; (J-6) so does a
    120 x 90 px seal in the body (its pixels alone no longer clear it; a header or footer logo: test_d12g_guards)."""
    if not TEMPLATE.is_file() or not kordoc_bridge.available():
        pytest.skip("the pinned kordoc is not installed")
    files = {"zero": _template_with_picture(tmp_path / "zero.hwpx", (0, 0), _png(400, 300)),
             "set": _template_with_picture(tmp_path / "set.hwpx", (42000, 28000), _png(400, 300)),
             "seal": _template_with_picture(tmp_path / "seal.hwpx", (0, 0), _png(120, 90))}
    parsed = kordoc_bridge.parse_many(list(files.values()))
    got = {k: parsed[str(p)] for k, p in files.items()}
    assert all(pd.ok for pd in got.values()), {k: pd.error for k, pd in got.items()}
    for k in ("zero", "set"):
        assert any(b.kind == "image" for b in got[k].blocks)
        pages = got[k].unread["pages"]
        assert pages and all(v == ["IMAGE"] for v in pages.values()), (k, got[k].unread)
    assert got["seal"].unread == {"doc": [], "pages": {"1": ["IMAGE"]}}, got["seal"].unread  # an earlier revision: no page


# ---- I-7: logos and seals (reviewer B 3, residuals 1-2; probe u2) ---------------------------------------------------------

def test_pixel_sizes_are_read_from_the_image_headers():
    jpeg = (b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
            b"\xff\xc0\x00\x11\x08\x00\x5a\x00\x78\x03\x01\x22\x00\x02\x11\x01\x03\x11\x01")
    gif = b"GIF89a" + struct.pack("<HH", 64, 32) + b"\x00" * 8
    bmp = b"BM" + b"\x00" * 16 + struct.pack("<ii", 300, -200) + b"\x00" * 8
    webp = b"RIFF\x00\x00\x00\x00WEBPVP8X" + b"\x00" * 8 + (639).to_bytes(3, "little") + (479).to_bytes(3, "little")
    assert kordoc_bridge.pixel_size(_png(150, 120)) == (150, 120)
    assert kordoc_bridge.pixel_size(jpeg) == (120, 90)
    assert kordoc_bridge.pixel_size(gif) == (64, 32)
    assert kordoc_bridge.pixel_size(bmp) == (300, 200)
    assert kordoc_bridge.pixel_size(webp) == (640, 480)
    assert kordoc_bridge.pixel_size(b"\xd7\xcd\xc6\x9a" + b"\x00" * 40) is None   # WMF: no pixel size
    assert kordoc_bridge.pixel_size(b"") is None


def test_image_pixels_from_bytes_and_from_written_files(tmp_path):
    (tmp_path / "images" / "doc").mkdir(parents=True)
    (tmp_path / "images" / "doc" / "image_002.png").write_bytes(_png(800, 600))
    data = {"images": [_img("image_001.png", 90, 40),
                       {"filename": "image_002.png", "mimeType": "image/png", "path": "images/doc/image_002.png"},
                       {"filename": "image_003.emf", "data": base64.b64encode(b"\x01\x00\x00\x00" * 8).decode()}]}
    assert kordoc_bridge.image_pixels(data, tmp_path) == {"image_001.png": (90, 40), "image_002.png": (800, 600)}
    assert kordoc_bridge.image_pixels(data) == {"image_001.png": (90, 40)}   # no folder: the file's size is unknown


def _logo_doc(ft: str, px: tuple[int, int] | None, page_quality: bool = True) -> dict:
    blocks = [{"type": "paragraph", "text": t["text"], "pageNumber": 1, **({"bbox": t["bbox"]} if ft == "pdf" else {})}
              for t in DAY]
    blocks.append({"type": "image", "text": "image_001.png", "pageNumber": 1})
    data = {"fileType": ft, "pageCount": 1, "blocks": blocks,
            "images": [_img("image_001.png", *px)] if px else [{"filename": "image_001.png", "mimeType": "image/wmf"}]}
    if ft == "pdf" and page_quality:
        data["pageQuality"] = [{"page": 1, "textChars": 80}]
    return data


@pytest.mark.parametrize("ft", ["pdf", "hwp", "hwpx"])
@pytest.mark.parametrize("px, marked", [
    ((180, 120), True),     # a logo or seal: under 200 x 200 px; an earlier revision (J-6): its place is not known, it counts
    ((199, 199), True),     # (both were not marked)
    ((200, 150), True),     # as wide as a short line of scanned text
    ((640, 120), True),     # a letterhead banner: may hold words
    (None, True),           # size unknown (WMF): counts
])
def test_small_pictures_do_not_mark_their_page(ft, px, marked):
    """reviewer B 3 / residuals 1-2: one logo on a typed plan turned every «not found» over it into 판단 유보; an earlier revision skipped
    pictures under 200 x 200 px, which reviewer A 3 showed can hold the deciding words («야간 21:00»). (J-6) size
    alone never clears a picture: kordoc gives none of these a position, so every one counts."""
    st = kordoc_bridge.parse_json({"success": True, **_logo_doc(ft, px)}).unread
    assert (st["pages"] == {"1": ["IMAGE"]}) is marked, (ft, px, st)


@pytest.mark.parametrize("px, expected", [((150, 150), ("defer", "scan")), ((900, 1200), ("defer", "scan"))])
def test_a_logo_leaves_the_not_found_finding(home, px, expected):
    """u2: «야간 프로그램 없음 · 해당 없음» over a typed schedule with a logo stayed 충족; (J-6) a PDF
    logo, without a position, holds it like a large picture (the usability cost of «size alone never clears»)."""
    js, _ = _unread_case(_logo_doc("pdf", px))
    assert (js["C-05"]["verdict"], js["C-05"]["guard"]) == expected, js["C-05"]["reason"]


def test_a_picture_on_every_page_is_a_header_logo():
    """A picture repeated on every page of a document of several pages did not mark them; (J-6)
    repetition alone never clears it (reviewer A 3: a schedule picture repeated on every page is content): it counts unless
    its uses lie in a header or footer (`image_places`); the same picture on one page of two counts too."""
    two = [{"type": "paragraph", "text": "1일차 일정", "pageNumber": 1}, {"type": "image", "text": "image_001.png",
                                                                       "pageNumber": 1},
           {"type": "paragraph", "text": "2일차 일정", "pageNumber": 2}, {"type": "image", "text": "image_001.png",
                                                                       "pageNumber": 2}]
    st = kordoc_bridge.parse_json({"success": True, "fileType": "hwpx", "pageCount": 2, "blocks": two}).unread
    assert st == {"doc": [], "pages": {"1": ["IMAGE"], "2": ["IMAGE"]}}         # an earlier revision: {} (repetition cleared it)
    st = kordoc_bridge.parse_json({"success": True, "fileType": "hwpx", "pageCount": 2, "blocks": two[:3]}).unread
    assert st == {"doc": [], "pages": {"1": ["IMAGE"]}}
    places = {"image_001.png": [{"share": 0.3, "band": "header"}]}               # repeated, in the header band
    st = kordoc_bridge.parse_json({"success": True, "fileType": "hwpx", "pageCount": 2, "blocks": two},
                                  image_places=places).unread
    assert st == {"doc": [], "pages": {}, "decoration": ["image_001.png"]}


# ---- I-6: a picture OCR did not read marks its page even when OCR ran on the page (reviewer A residual 3) ---------------

def _ocr_page(regions_only: bool | None) -> dict:
    data = _logo_doc("pdf", (900, 600))
    data["pageQuality"] = [{"page": 1, "textChars": 300, "ocrApplied": regions_only is not None}]
    if regions_only is not None:
        data["ocrLines"] = [{"pageNumber": 1, "width": 1785, "height": 2526, "scale": 3, "deskewAngle": 0,
                             **({"regionsOnly": True} if regions_only else {}), "lines": []}]
    return data


@pytest.mark.parametrize("regions_only, marked", [
    (True, True),     # reviewer A residual 3: kordoc OCR'd only its large regions; this picture may be another one
    (None, True),     # no OCR on the page
    (False, False),   # the whole page was rendered and OCR'd: its pictures were read
])
def test_a_page_ocrd_only_in_regions_keeps_its_pictures_counted(home, regions_only, marked):
    st = kordoc_bridge.parse_json({"success": True, **_ocr_page(regions_only)}).unread
    assert (st["pages"] == {"1": ["IMAGE"]}) is marked, st
    js, _ = _unread_case(_ocr_page(regions_only))
    assert (js["C-05"]["verdict"], js["C-05"]["guard"]) == (("defer", "scan") if marked else ("met", None))


@pytest.mark.parametrize("ocr_part, expected", [(True, ("defer", "scan")), (False, ("supplement", None))])
def test_model_holds_respect_ordinary_ocr_markers(home, ocr_part, expected):
    """reviewer A residual 3: _unread_doc_hold kept a model «보완 필요» over a document holding scanned text, while the rule
    items' absence guards hold such findings; now both use the same markers."""
    use_table(keep={"C-04"})
    cid = store.create_case("2026-9862", "가상 야외형", "test")
    add_doc(cid, "행사계획서.pdf", "plan", [(1, "안전관리 계획", True), (1, "비상 연락망 운영", True),
                                         (2, "붙임: 야간 안전 배치표(스캔)", not ocr_part)], page_count=2)
    store.replace_fields(cid, [v.to_dict() for v in extract.extract_case(cid)])
    with llm.use_client(FakeLLM({"C": math.log(0.95), "A": math.log(0.05)}).client()):
        judge.run_case(cid, background=False)
    j = by_item(cid)["C-04"]
    assert (j["verdict"], j["guard"]) == expected, j["reason"]
    if ocr_part:
        assert "행사계획서 스캔·사진 부분 원문 확인" in j["reason"]


# ---- I-3: no implicit supersession of a document with any unread state (reviewer A 2, reviewer B 5) ----------------------------

def _stored(cid: str, folder: Path, name: str, dt: str, lines: list[str], ok: int = 1, unread: dict | None = None,
            unplaced: list[int] | None = None, page_count: int = 1) -> str:
    p = folder / name
    p.write_bytes(b"fictional")
    did = store.add_document(cid, filename=name, doc_type=dt, parse_ok=ok, page_count=page_count if ok else 0,
                             file_type=name.rsplit(".", 1)[1], stored_path=str(p),
                             parse_rev=pipeline.PARSE_REV if ok else None,
                             unread_json=json.dumps(unread) if unread is not None else None,
                             ocr_unplaced=json.dumps(unplaced) if unplaced is not None else None)
    store.replace_blocks(did, [{"page": 1, "seq": i + 1, "kind": "paragraph", "text": t, "table": None, "bbox": None,
                                "styled": True} for i, t in enumerate(lines)])
    return did


ANNEX_STATES = {
    # reviewer A 2: read, but a section was lost (a document-level marker)
    "partial parse": dict(unread={"doc": ["PARTIAL_PARSE"], "pages": {}}),
    "page marker": dict(unread={"doc": [], "pages": {"1": ["IMAGE"]}}),
    "unplaced OCR line": dict(unplaced=[1]),
    "page without text": dict(page_count=2, ftype="pdf"),
    "not read at all": dict(ok=0),
}


def _supplement_over(monkeypatch, tmp_path, state: dict, annex_name: str, supplement: str,
                     keep: set[str], doc_type: str = "plan") -> tuple[str, dict]:
    """u3b-shaped: a readable plan, an annex of `doc_type` in the given unread state, then a supplement read by a fixed
    engine result and typed as `doc_type` (so the supersession rule, not the classifier, decides)."""
    from docassist import classify
    from docassist.models import Block, DocType, ParsedDoc

    use_table(keep=keep)
    monkeypatch.setattr(classify, "classify_document", lambda filename, parsed: (DocType(doc_type), 0.95, "rule"))
    cid = store.create_case("2026-9906", "가상 야외형", "test")
    src = tmp_path / "src"
    src.mkdir()
    _stored(cid, src, "사용신청서.hwpx", "application", ["행사 유형: 일반단체 야외형", "행사 장소: 가상시민문화회관"])
    _stored(cid, src, "행사일정표.hwpx", "schedule", ["1일차 2026. 10. 14. 13:00~14:00 개회",
                                                   "3일차 2026. 10. 16. 10:00~11:00 폐회"])
    _stored(cid, src, "행사계획서.hwpx", "plan", ["행사 기간: 2026. 10. 14.~10. 16.", "행사 장소: 가상시민문화회관"])
    name = annex_name.rsplit(".", 1)[0] + "." + state.get("ftype", annex_name.rsplit(".", 1)[1])
    annex = _stored(cid, src, name, doc_type, [] if state.get("ok") == 0 else ["붙임: 저녁 일정"],
                    ok=state.get("ok", 1), unread=state.get("unread"), unplaced=state.get("unplaced"),
                    page_count=state.get("page_count", 1))
    rev = src / supplement
    rev.write_bytes(b"fictional")
    monkeypatch.setattr(kordoc_bridge, "parse_many", lambda paths, timeout=600: {str(p): ParsedDoc(
        ok=True, file_type="hwpx", page_count=1, blocks=[
            Block(page=1, seq=1, kind="paragraph", text="행사 기간: 2026. 10. 14.~10. 16."),
            Block(page=1, seq=2, kind="paragraph", text="행사 장소: 가상시민문화회관")]) for p in paths})
    new = pipeline.add_supplement(cid, [rev], "보완자료")
    return annex, {"after": _extract_and_judge(cid), "new": store.get_document(new[0]), "cid": cid}


@pytest.mark.parametrize("state", list(ANNEX_STATES))
def test_a_supplement_never_hides_an_annex_with_unread_content(home, monkeypatch, tmp_path, state):
    """reviewer A 2: the fallback replacement excluded only failed parses: a revised plan under another name superseded a
    partly unread annex, its markers went with it, and C-05 «해당 없음» and D-01 lost their holds."""
    annex, res = _supplement_over(monkeypatch, tmp_path, ANNEX_STATES[state], "행사계획서_붙임_저녁일정.hwpx",
                                  "행사계획서_개정안.hwpx", {"C-05", "D-01"})
    assert res["new"]["supersedes"] != annex
    assert annex in {d["id"] for d in store.list_documents(res["cid"])}  # still current
    for item in ("C-05", "D-01"):
        j = res["after"][item]
        assert (j["verdict"], j["guard"]) == ("defer", "scan"), (state, item, j["reason"])


def test_a_readable_document_is_still_superseded_by_the_fallback(home, monkeypatch, tmp_path):
    """An annex read in full was superseded by a revised plan under another name (the «latest document» fallback);
    (J-7, reviewer B 7) there is no implicit fallback: the new plan is added beside the annex."""
    annex, res = _supplement_over(monkeypatch, tmp_path, {}, "행사계획서_붙임_저녁일정.hwpx", "행사계획서_개정안.hwpx",
                                  {"C-05"})
    assert res["new"]["supersedes"] is None and annex in {d["id"] for d in store.list_documents(res["cid"])}


@pytest.mark.parametrize("annex_name, supplement, doc_type, replaced", [
    ("행사계획서_1차.hwp", "행사계획서_2차.hwpx", "plan", False),           # reviewer B 5: two sessions, not a revision
    ("보험증권_20261014.pdf", "보험증권_20261015.pdf", "insurance", False),  # two dates
    ("행사계획서_붙임.hwp", "행사계획서_붙임_수정.hwpx", "plan", True),       # explicit revision words
    ("행사계획서_붙임.hwp", "행사계획서_붙임_수정본(1).hwpx", "plan", True),
    ("행사계획서_붙임.hwp", "행사계획서_붙임_v2.hwpx", "plan", True),
    ("행사계획서_붙임.hwp", "행사계획서_붙임_최종.hwpx", "plan", True),
    ("보험증권.pdf", "보험증권_재발급.pdf", "insurance", False),    # an earlier revision (J-5): «재발급» is no revision word (was True)
    ("행사계획서.hwp", "행사계획서_보완.hwp", "plan", False),      # reviewer B 5: «보완» names an addendum
    ("보험증권_2026-1-12.pdf", "보험증권_2026-11-2.pdf", "insurance", False),  # reviewer A 5: two dates, never one stem
    ("보험증권_2026-1-12.pdf", "보험증권_2026-01-12_수정.pdf", "insurance", True),
])
def test_only_an_explicit_revision_replaces_an_unread_document(home, monkeypatch, tmp_path, annex_name, supplement,
                                                              doc_type, replaced):
    annex, res = _supplement_over(monkeypatch, tmp_path, ANNEX_STATES["not read at all"], annex_name, supplement,
                                  {"C-05"}, doc_type=doc_type)
    assert res["new"]["doc_type"] == doc_type
    assert (res["new"]["supersedes"] == annex) is replaced, res["new"]["supersedes"]
    if not replaced:  # the unread file stays current and named in the gate
        assert annex in {d["id"] for d in judge.unreadable_documents(res["cid"])}


@pytest.mark.parametrize("name, stem", [
    ("행사계획서_수정본(1).hwpx", "행사계획서"), ("행사계획서_v2.hwp", "행사계획서"), ("행사계획서_최종_수정.hwpx", "행사계획서"),
    ("행사계획서_재제출.pdf", "행사계획서"),
    ("보험가입증명서_재발급.pdf", "보험가입증명서재발급"),        # an earlier revision (J-5): no revision word (was «보험가입증명서»)
    ("행사계획서_1차.hwp", "행사계획서1차"), ("행사계획서_2차.hwpx", "행사계획서2차"),
    # an earlier revision (J-5, reviewer A 5): dates normalised, numeric separators kept (were «보험증권20261014», «행사계획서20261015»)
    ("보험증권_20261014.pdf", "보험증권2026-10-14"), ("행사계획서_2026-10-15.pdf", "행사계획서2026-10-15"),
    ("보험증권_2026-1-12.pdf", "보험증권2026-01-12"), ("보험증권_2026-11-2.pdf", "보험증권2026-11-02"),
    ("행사계획서_1.2.hwp", "행사계획서1.2"), ("행사계획서_12.hwp", "행사계획서12"),
    ("행사계획서_사본.pdf", "행사계획서사본"), ("행사계획서_보완.hwp", "행사계획서보완"), ("Plan_final.pdf", "planfinal"),
])
def test_revision_stem(name, stem):
    assert pipeline.revision_stem(name) == stem


def test_has_unread_state(monkeypatch):
    d = {"id": "d_x", "filename": "a.hwpx", "doc_type": "plan", "parse_ok": 1, "file_type": "hwpx",
         "unread_json": json.dumps({"doc": [], "pages": {}})}
    blocks = [{"id": 1, "page": 1, "seq": 1, "kind": "paragraph", "text": "본문", "styled": 1}]
    monkeypatch.setattr(rules.store, "list_blocks", lambda did, page=None: blocks)  # no data folder needed
    assert not rules.has_unread_state(d)
    assert rules.has_unread_state({**d, "unread_json": json.dumps({"doc": ["PARTIAL_PARSE"], "pages": {}})})
    assert rules.has_unread_state({**d, "unread_json": json.dumps({"doc": [], "pages": {"1": ["IMAGE"]}})})
    assert rules.has_unread_state({**d, "ocr_unplaced": "[1]"})
    assert rules.has_unread_state({**d, "parse_ok": 0})
    blocks[0] = {"id": 1, "page": 1, "seq": 1, "kind": "paragraph", "text": "스캔 본문", "styled": 0}
    assert not rules.has_unread_state(d)  # text read by OCR is read (it holds «not found» through its own marker)


# ---- I-4: insurance identity keeps identifier punctuation (reviewer A 3) --------------------------------------------------

def _certificates(scan_lines: list[str], typed_lines: list[str]) -> dict:
    use_table(keep={"C-03"})
    cid = store.create_case("2026-9864", "가상 보험", "test")
    add_doc(cid, "보험증명_스캔.pdf", "insurance", [(1, t, False) for t in scan_lines])
    add_doc(cid, "보험증명_전자.pdf", "insurance", [(1, t, True) for t in typed_lines])
    return _extract_and_judge(cid)["C-03"]


BASE = ["증권번호: 2026-A-0001", "대인 배상(1인당): 1억 원", "보험사: 가상화재"]


def test_two_readings_that_differ_by_punctuation_are_not_one_record(home):
    """reviewer A 3: insured readings «제1.2문화원» and «제12문화원» on the scan collapsed to one value: same_record and
    C-03 met with no guard."""
    j = _certificates(BASE + ["피보험자: 제1.2문화원", "피보험자: 제12문화원"], BASE + ["피보험자: 제12문화원"])
    assert (j["verdict"], j["guard"]) == ("defer", "scan"), j["reason"]


@pytest.mark.parametrize("scan_insured, typed_insured", [
    ("제12문화원", "제12문화원"),
    ("제1.2문화원", "제1.2 문화원"),            # spacing folds
    ("가상문화원(주)", "가상문화원"),             # a company form folds
    ("주식회사 가상문화원", "㈜가상문화원"),
])
def test_one_reading_on_each_side_that_agrees_is_one_record(home, scan_insured, typed_insured):
    j = _certificates(BASE + [f"피보험자: {scan_insured}"], BASE + [f"피보험자: {typed_insured}"])
    assert (j["verdict"], j["guard"]) == ("met", None), j["reason"]


def test_record_of_folds_only_spacing_and_company_forms():
    from docassist.models import FieldValue

    def ctx(vals):
        return judge.CaseContext(case={"id": "c"}, documents=[], criteria={}, fields=[
            FieldValue(key=k, value=v, raw=v, doc_id="a", page=1, snippet=v, confidence=0.9, doc_type="insurance")
            for k, v in vals])

    r = ctx([("insured", "제1.2문화원"), ("insured", "제12문화원"), ("insurer", "가상화재(주)"),
             ("insurer", "가상 화재")]).record_of("a")
    assert r["insured"] == {"제1.2문화원", "제12문화원"} and r["insurer"] == {"가상화재"}
    r = ctx([("insured", "A/B문화원"), ("insured", "AB문화원"), ("insured", "가상(본관)"), ("insured", "가상본관")]).record_of("a")
    assert len(r["insured"]) == 4


# ---- I-9: group words stand alone (reviewer B 6; probe v1) ------------------------------------------------------------------

@pytest.mark.parametrize("value", [
    "일반단체 야외형 (개인정보 수집 동의서 첨부)",       # reviewer B 6
    "일반단체 야외형(가족관계증명서 첨부)",
    "일반단체야외형",
    "야외형 · 일반단체 (개인정보 처리 동의)",
])
def test_a_group_word_inside_another_word_names_no_group(value):
    assert extract.read_type_list(value)[0] == "plain", value
    assert judge.type_matches(extract.ticked_types(value), ["일반단체 야외형"])


@pytest.mark.parametrize("value", ["일반단체 가족 야외형", "야외형 (일반단체·개인 모두 가능)", "가족야외형 · 일반단체",
                                   "일반단체 개인 참가 야외형"])
def test_two_groups_standing_alone_stay_unclear(value):
    assert extract.read_type_list(value) == ("unclear", []), value


def test_the_personal_data_note_does_not_hold_the_office_items_end_to_end(home):
    use_table(rules_only=True)
    cid = store.create_case("2026-9868", "가상 행사", "test")
    add_doc(cid, "사용신청서.hwp", "application", ["행사 유형: 일반단체 야외형 (개인정보 수집 동의서 첨부)",
                                               "참가 대상: 시민 누구나"], file_type="hwp")
    add_doc(cid, "행사계획서.hwpx", "plan", ["행사 기간: 2026. 10. 14.~10. 16.", "참가 인원: 60명"], file_type="hwpx")
    js = _extract_and_judge(cid)
    assert all(js[i]["guard"] != "scope" for i in ("D-01", "B-03", "D-02", "A-03"))
    assert store.get_case(cid)["meta"]["scope"]["status"] == "match"
