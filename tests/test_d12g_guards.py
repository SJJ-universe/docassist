"""D12 review fixes, round 7, code guards. Each test reproduces a finding of the adversarial confirmation
reviews of the code (reviewer A 3, 4, 5; reviewer B, 6, 7, 8, 9 with probes p5, p7, p9) and checks a nearby case it
must not break. Fictional data only.

  J-5  revision words are exactly «수정», «수정본», «최종», «재제출», «v2», «(1)»; stems keep numeric separators and
       normalise dates
  J-6  size or repetition alone never clears a picture: decoration needs a place in the header or footer band AND a
       small or repeated picture; without a position it counts; an HWPX use of unknown size makes the size unknown;
       a document read before an earlier revision has an unknown unread state until it is read again, and a supplement reads old
       documents again before anything is decided
  J-7  no implicit fallback supersession: only a same-stem file supersedes
  J-8  only «개인정보», «개인별», «가족관계» name no group
  J-9  audit name fields: a source is a file name or a practice label, a caller ASCII identifiers, a kind an ASCII
       «…Error»/«…Exception» or a known name, a person's name at most 20 letters without sentence punctuation
"""

from __future__ import annotations

import ast
import base64
import json
import re
import struct
import zipfile
import zlib
from pathlib import Path

import pytest

from docassist import __version__, extract, judge, kordoc_bridge, llm, models, pipeline, rules, store

from .d12b_util import add_doc, use_table
from .test_d12e_guards import HWP_DAY
from .test_d12f_guards import ANNEX_STATES, _extract_and_judge, _supplement_over
from .test_d12f_d02 import SENTENCE, _check
from .test_s2a_llm import offline_client

ROOT = Path(__file__).resolve().parent.parent
PKG = ROOT / "docassist"
TEMPLATE = ROOT / "vendor" / "kordoc" / "node_modules" / "kordoc" / "templates" / "간이기안문_서식.hwpx"


@pytest.fixture(autouse=True)
def _no_model(monkeypatch):
    monkeypatch.setattr(llm, "_override", offline_client())


def _png(w: int, h: int) -> bytes:
    raw = b"".join(b"\x00" + b"\xff\xff\xff" * w for _ in range(h))

    def chunk(t: bytes, d: bytes) -> bytes:
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def _img(name: str, w: int, h: int) -> dict:
    return {"filename": name, "data": base64.b64encode(_png(w, h)).decode("ascii"), "mimeType": "image/png"}


# ---- J-6: decoration needs a place in the header or footer band (reviewer A 3, 4; reviewer B 6 and residuals) --------------

def _pictured(ft: str, px: tuple[int, int], pages: int = 1, on: tuple[int, ...] = (1,)) -> dict:
    blocks = []
    for p in range(1, pages + 1):
        blocks.append({"type": "paragraph", "text": f"{p}일차 09:00~12:00 걷기", "pageNumber": p})
        if p in on:
            blocks.append({"type": "image", "text": "image_001.png", "pageNumber": p})
    return {"success": True, "fileType": ft, "pageCount": pages, "blocks": blocks,
            "images": [_img("image_001.png", *px)]}


@pytest.mark.parametrize("ft, px, pages, on, places, marked", [
    # reviewer A 3: a 180 x 120 picture can hold «야간 21:00»; a large picture repeated on every page is content
    ("hwp", (180, 120), 1, (1,), None, True),
    ("hwp", (1200, 800), 2, (1, 2), None, True),
    ("pdf", (150, 150), 1, (1,), None, True),                     # a PDF logo: kordoc gives it no position
    ("hwpx", (180, 120), 1, (1,), [{"share": 0.005, "band": None}], True),          # small, in the body
    # decoration: in a header or footer AND small or repeated
    ("hwpx", (180, 120), 1, (1,), [{"share": 0.005, "band": "header"}], False),
    ("hwpx", (180, 120), 1, (1,), [{"share": 0.005, "band": "footer"}], False),
    ("hwpx", (1200, 800), 2, (1, 2), [{"share": 0.3, "band": "header"}], False),    # repeated on every page
    ("hwpx", (1200, 800), 1, (1,), [{"share": 0.3, "band": "header"}], True),       # a large header picture, once
    ("hwpx", (180, 120), 1, (1,), [{"share": 0.05, "band": "header"}], True),       # small pixels, shown large
    # reviewer A 4: one use of unknown size makes the size unknown; one use in the body makes the place unknown
    ("hwpx", (180, 120), 1, (1,), [{"share": 0.0002, "band": "header"}, {"share": None, "band": "header"}], True),
    ("hwpx", (180, 120), 1, (1,), [{"share": 0.0002, "band": "header"}, {"share": 0.0002, "band": None}], True),
])
def test_decoration_needs_a_place_in_the_band(ft, px, pages, on, places, marked):
    data = _pictured(ft, px, pages, on)
    st = kordoc_bridge.parse_json(data, image_places={"image_001.png": places} if places else None).unread
    assert bool(st["pages"]) is marked, st
    assert ("decoration" in st) is (not marked), st


def _hwpx_twice(path: Path, sizes: list[str]) -> Path:
    """A minimal fictional HWPX whose one image is used twice in the body (each use with the given size tags)."""
    body = "".join(f'<hp:p><hp:run><hp:pic id="{n}">{s}<hc:img binaryItemIDRef="logo"/></hp:pic></hp:run></hp:p>'
                   for n, s in enumerate(sizes))
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("mimetype", "application/hwp+zip")
        z.writestr("Contents/content.hpf", '<opf:package xmlns:opf="o"><opf:manifest><opf:item id="logo" '
                   'href="BinData/logo.png" media-type="image/png"/></opf:manifest></opf:package>')
        z.writestr("Contents/section0.xml", '<hs:sec xmlns:hs="s" xmlns:hp="p" xmlns:hc="c"><hp:p><hp:run><hp:secPr>'
                   '<hp:pagePr width="60000" height="84000"/></hp:secPr></hp:run></hp:p>' + body + "</hs:sec>")
        z.writestr("BinData/logo.png", _png(100, 100))
    return path


def test_an_unknown_use_never_inherits_a_small_size(tmp_path):
    """reviewer A 4: the same image used at 1000 x 1000 and with no usable size (curSz 0 x 0) measured 0.02% of the page
    and its page was not marked; the unknown use was left out of the calculation."""
    path = _hwpx_twice(tmp_path / "plan.hwpx", ['<hp:curSz width="1000" height="1000"/>',
                                                 '<hp:curSz width="0" height="0"/>'])
    data = {"images": [{"filename": "image_001.png", "source": "BinData/logo.png"}]}
    places = kordoc_bridge.hwpx_image_places(path, data)
    assert [u["share"] is None for u in places["image_001.png"]] == [False, True]
    assert kordoc_bridge.hwpx_image_shares(path, data) == {"image_001.png": None}
    st = kordoc_bridge.parse_json({**_pictured("hwpx", (100, 100)), **data}, image_places=places).unread
    assert st["pages"] == {"1": ["IMAGE"]}
    # nearby: two known small uses give the largest share
    path = _hwpx_twice(tmp_path / "plan2.hwpx", ['<hp:curSz width="1000" height="1000"/>',
                                                  '<hp:curSz width="2000" height="2000"/>'])
    assert kordoc_bridge.hwpx_image_shares(path, data) == {"image_001.png": pytest.approx(4_000_000 / 5_040_000_000)}


def test_a_self_closing_header_never_spans_the_body(tmp_path):
    """A use is in the band only inside a header or footer element with content: an empty «<hp:header .../>» before
    the body never makes the body pictures after it header pictures."""
    path = tmp_path / "plan.hwpx"
    pic = '<hp:pic id="{n}"><hp:curSz width="1000" height="1000"/><hc:img binaryItemIDRef="logo"/></hp:pic>'
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("mimetype", "application/hwp+zip")
        z.writestr("Contents/content.hpf", '<opf:package xmlns:opf="o"><opf:manifest><opf:item id="logo" '
                   'href="BinData/logo.png" media-type="image/png"/></opf:manifest></opf:package>')
        z.writestr("Contents/section0.xml", '<hs:sec xmlns:hs="s" xmlns:hp="p" xmlns:hc="c"><hp:p><hp:run><hp:secPr>'
                   '<hp:pagePr width="60000" height="84000"/></hp:secPr><hp:ctrl><hp:header id="1"/></hp:ctrl>'
                   f'</hp:run></hp:p><hp:p><hp:run>{pic.format(n=1)}</hp:run></hp:p><hp:p><hp:run><hp:ctrl>'
                   f'<hp:footer id="2"><hp:subList>{pic.format(n=2)}</hp:subList></hp:footer></hp:ctrl></hp:run></hp:p>'
                   "</hs:sec>")
        z.writestr("BinData/logo.png", _png(100, 100))
    places = kordoc_bridge.hwpx_image_places(path, {"images": [{"filename": "image_001.png",
                                                               "source": "BinData/logo.png"}]})
    assert [u["band"] for u in places["image_001.png"]] == [None, "footer"]
    st = kordoc_bridge.parse_json({**_pictured("hwpx", (100, 100))}, image_places=places).unread
    assert st["pages"] == {"1": ["IMAGE"]} and "decoration" not in st      # one use in the body: its place is unknown


def _with_picture(path: Path, where: str, px: tuple[int, int], size: tuple[int, int]) -> Path:
    """The vendored kordoc HWPX template with one picture in its header, its footer or its body (fictional)."""
    w, h = size
    pic = (f'<hp:pic id="1900000099" zOrder="1" numberingType="PICTURE" textWrap="TOP_AND_BOTTOM" '
           f'textFlow="BOTH_SIDES" lock="0" dropcapstyle="None" href="" groupLevel="0" instid="99" reverse="0">'
           f'<hp:offset x="0" y="0"/><hp:orgSz width="{w}" height="{h}"/><hp:curSz width="0" height="0"/>'
           f'<hp:flip horizontal="0" vertical="0"/><hp:rotationInfo angle="0" centerX="{w // 2}" centerY="{h // 2}" '
           f'rotateimage="1"/><hp:imgRect><hc:pt0 x="0" y="0"/><hc:pt1 x="{w}" y="0"/><hc:pt2 x="{w}" y="{h}"/>'
           f'<hc:pt3 x="0" y="{h}"/></hp:imgRect><hp:imgClip left="0" right="{w}" top="0" bottom="{h}"/>'
           f'<hp:inMargin left="0" right="0" top="0" bottom="0"/><hp:imgDim dimwidth="{w}" dimheight="{h}"/>'
           f'<hc:img binaryItemIDRef="image1" bright="0" contrast="0" effect="REAL_PIC" alpha="0"/><hp:effects/>'
           f'<hp:sz width="{w}" widthRelTo="ABSOLUTE" height="{h}" heightRelTo="ABSOLUTE" protect="0"/>'
           f'<hp:pos treatAsChar="1" affectLSpacing="0" flowWithText="1" allowOverlap="0" holdAnchorAndSO="0" '
           f'vertRelTo="PARA" horzRelTo="PARA" vertAlign="TOP" horzAlign="LEFT" vertOffset="0" horzOffset="0"/>'
           f'<hp:outMargin left="0" right="0" top="0" bottom="0"/></hp:pic>')
    with zipfile.ZipFile(TEMPLATE) as src, zipfile.ZipFile(path, "w") as dst:
        for info in src.infolist():
            data = src.read(info.filename)
            if info.filename == "Contents/content.hpf":
                data = data.decode("utf-8").replace(
                    "</opf:manifest>", '<opf:item id="image1" href="BinData/image1.png" media-type="image/png" '
                                       'isEmbeded="1"/></opf:manifest>').encode("utf-8")
            elif info.filename == "Contents/section0.xml":
                s = data.decode("utf-8")
                if where in ("header", "footer"):
                    ctrl = (f'<hp:ctrl><hp:{where} id="1" applyPageType="BOTH"><hp:subList id="" '
                            f'textDirection="HORIZONTAL" lineWrap="BREAK" vertAlign="TOP" linkListIDRef="0" '
                            f'linkListNextIDRef="0" textWidth="48190" textHeight="4252" hasTextRef="0" hasNumRef="0">'
                            f'<hp:p id="0" paraPrIDRef="0" styleIDRef="0" pageBreak="0" columnBreak="0" merged="0">'
                            f'<hp:run charPrIDRef="0">{pic}</hp:run></hp:p></hp:subList></hp:{where}></hp:ctrl>')
                    k = s.index("</hp:secPr>") + len("</hp:secPr>")
                    s = s[:k] + ctrl + s[k:]
                else:
                    s = s.replace("</hs:sec>", f'<hp:p id="9001" paraPrIDRef="0" styleIDRef="0" pageBreak="0" '
                                                f'columnBreak="0" merged="0"><hp:run charPrIDRef="0">{pic}</hp:run>'
                                                "</hp:p></hs:sec>")
                data = s.encode("utf-8")
            dst.writestr(info, data)
        dst.writestr("BinData/image1.png", _png(*px))
    return path


def test_the_pinned_kordoc_and_header_or_footer_pictures(tmp_path):
    """The real kordoc read of fictional HWPX files: kordoc reads a header or footer's text apart and sweeps its picture
    to the end of the document as an image block. A small logo there is decoration (recorded, its page not marked); a
    large banner there, shown once, counts; the same small logo in the body counts (its place is not known)."""
    if not TEMPLATE.is_file() or not kordoc_bridge.available():
        pytest.skip("the pinned kordoc is not installed")
    files = {"header": _with_picture(tmp_path / "h.hwpx", "header", (120, 90), (7087, 5315)),
             "footer": _with_picture(tmp_path / "f.hwpx", "footer", (120, 90), (7087, 5315)),
             "banner": _with_picture(tmp_path / "b.hwpx", "header", (1200, 300), (48000, 12000)),
             "body": _with_picture(tmp_path / "o.hwpx", "body", (120, 90), (7087, 5315))}
    parsed = kordoc_bridge.parse_many(list(files.values()))
    got = {k: parsed[str(p)] for k, p in files.items()}
    assert all(pd.ok and any(b.kind == "image" for b in pd.blocks) for pd in got.values())
    assert got["header"].unread == {"doc": [], "pages": {}, "decoration": ["image_001.png"]}
    assert got["footer"].unread == {"doc": [], "pages": {}, "decoration": ["image_001.png"]}
    assert got["banner"].unread == {"doc": [], "pages": {"1": ["IMAGE"]}}
    assert got["body"].unread == {"doc": [], "pages": {"1": ["IMAGE"]}}


@pytest.mark.parametrize("band, expected", [("header", "yes"), (None, "hold")])
def test_the_consultation_line_beside_a_picture(home, band, expected):
    """J-1/J-6 through the real path (kordoc JSON -> parse_json -> _store_parse -> extract -> judge): the evaluation
    set's section with a picture after it (where kordoc puts a swept header logo) is 충족 only when the parse found the
    picture to be decoration."""
    use_table(keep={"D-02"})
    cid = store.create_case("2026-9951", "가상 구청 협의", "test")
    did = store.add_document(cid, filename="행사계획서.hwpx", doc_type="plan", parse_ok=1, file_type="hwpx")
    data = {"success": True, "fileType": "hwpx", "pageCount": 1, "images": [_img("image_001.png", 120, 90)],
            "blocks": [{"type": "paragraph", "text": "행사 유형: 일반단체 야외형", "pageNumber": 1},
                       {"type": "paragraph", "text": "현장 책임자: 김민수", "pageNumber": 1},
                       {"type": "heading", "text": "구청 협의", "pageNumber": 1},
                       {"type": "paragraph", "text": "□ " + SENTENCE, "pageNumber": 1},
                       {"type": "image", "text": "image_001.png", "pageNumber": 1}]}
    pd = kordoc_bridge.parse_json(data, image_places={"image_001.png": [{"share": 0.006, "band": band}]})
    pipeline._store_parse(did, pd)  # noqa: SLF001
    store.update_document(did, page_count=1, parse_rev=pipeline.PARSE_REV)
    _check(_extract_and_judge(cid)["D-02"], expected)


def _old_schedule(cid: str, tmp_path: Path, rev: int | None, stored: bool = True) -> str:
    copy = tmp_path / f"행사일정표_{rev}.hwpx"
    copy.write_bytes(b"fictional")
    did = add_doc(cid, "행사일정표.hwpx", "schedule", [t["text"] for t in HWP_DAY], file_type="hwpx")
    store.update_document(did, parse_rev=rev, stored_path=str(copy) if stored else None, unread_json=None)
    return did


@pytest.mark.parametrize("rev, stored, unknown", [
    (4, True, True), (3, False, True),       # read by an earlier revision / an earlier revision: no record of what was not read (reviewer B 6)
    (None, True, True),                      # read by an earlier revision or earlier from a file (no revision then)
    (5, True, False), (7, True, False),      # read by an earlier revision or later: the record stands
    (None, False, False),                    # a row made without a file: what it records
])
def test_a_document_without_a_parse_revision_has_an_unknown_unread_state(home, tmp_path, rev, stored, unknown):
    use_table(keep={"C-05"})
    cid = store.create_case("2026-9952", "가상 야외형", "test")
    add_doc(cid, "사용신청서.hwpx", "application", ["행사 유형: 일반단체 야외형"], file_type="hwpx")
    add_doc(cid, "행사계획서.hwpx", "plan", ["행사 기간: 2026. 10. 14.~10. 16."], file_type="hwpx")
    did = _old_schedule(cid, tmp_path, rev, stored)
    d = store.get_document(did)
    assert (rules.unread_state(d)["doc"] == [rules.READ_BEFORE]) is unknown
    assert rules.has_unread_state(d) is unknown
    c05 = _extract_and_judge(cid)["C-05"]   # judged without a re-read (the engine is not run here)
    assert (c05["verdict"], c05["guard"]) == (("defer", "scan") if unknown else ("met", None)), c05["reason"]
    if unknown:
        assert "행사일정표 일부를 읽지 못함" in c05["reason"]


def test_a_supplement_reads_old_documents_again_before_deciding(home, monkeypatch, tmp_path):
    """reviewer B 6 (S3): a plan read by an earlier revision counted as read in full and a supplement under another name superseded it;
    now the old documents are read again first (and, J-7, a file under another name supersedes nothing)."""
    from docassist import classify
    from docassist.models import Block, DocType, ParsedDoc

    use_table(keep={"C-05"})
    monkeypatch.setattr(classify, "classify_document", lambda filename, parsed: (DocType.PLAN, 0.95, "rule"))
    cid = store.create_case("2026-9953", "가상 야외형", "test")
    old = _old_schedule(cid, tmp_path, 4)
    store.update_document(old, doc_type="plan", filename="행사계획서.hwpx")
    calls: list[list[str]] = []
    reread = ParsedDoc(ok=True, file_type="hwpx", page_count=1, blocks=[
        Block(page=1, seq=1, kind="paragraph", text="1일차 09:00~12:00 걷기"),
        Block(page=1, seq=2, kind="image", text="image_001.png")], unread={"doc": [], "pages": {"1": ["IMAGE"]}})
    monkeypatch.setattr(kordoc_bridge, "parse_many", lambda paths, timeout=600: calls.append(list(paths)) or {
        str(p): reread for p in paths})
    new_file = tmp_path / "사업계획서.hwpx"
    new_file.write_bytes(b"fictional")
    new = pipeline.add_supplement(cid, [new_file], "사업계획서.hwpx")
    d = store.get_document(old)
    assert len(calls) == 2 and calls[1] == [d["stored_path"]]          # the new file, then the old copy
    assert d["parse_rev"] == pipeline.PARSE_REV and json.loads(d["unread_json"])["pages"] == {"1": ["IMAGE"]}
    assert store.get_document(new[0])["supersedes"] is None


# ---- J-7: no implicit fallback supersession (reviewer B 7, probe p5 S2) ------------------------------------------------

def test_a_file_under_another_name_supersedes_nothing(home, monkeypatch, tmp_path):
    """reviewer B 7: the revised plan superseded the latest document of its type, a readable night annex, and C-05 became
    «해당 없음»; now it is added beside the plan and the annex, which stay current."""
    annex, res = _supplement_over(monkeypatch, tmp_path, {}, "행사계획서_붙임_야간일정.hwpx", "사업계획서.hwpx", {"C-05"})
    current = {d["id"] for d in store.list_documents(res["cid"])}
    assert res["new"]["supersedes"] is None and annex in current and res["new"]["id"] in current
    assert len([d for d in store.list_documents(res["cid"]) if d["doc_type"] == "plan"]) == 3


@pytest.mark.parametrize("supplement", ["행사계획서.hwpx", "행사계획서_수정.hwpx", "행사계획서(1).hwpx", "행사계획서_v3.hwpx"])
def test_a_same_stem_file_still_supersedes(home, monkeypatch, tmp_path, supplement):
    annex, res = _supplement_over(monkeypatch, tmp_path, {}, "행사계획서_붙임.hwpx", supplement, {"C-05"})
    target = store.get_document(res["new"]["supersedes"])
    assert target is not None and target["filename"] == "행사계획서.hwpx" and annex != target["id"]


# ---- J-5: the revision words, separators and dates (reviewer B 5, reviewer A 5) ----------------------------------------------

@pytest.mark.parametrize("name, same", [
    ("보고서_수정.hwp", True), ("보고서_수정본.hwp", True), ("보고서_최종.hwp", True), ("보고서_재제출.hwp", True),
    ("보고서_v2.hwp", True), ("보고서_V3.hwp", True), ("보고서(1).hwp", True), ("보고서（2）.hwp", True),
    ("보고서_최종_수정본(1).hwp", True), ("보고서.pdf", True),
    # removed by J-5, or never revision words
    ("보고서_보완.hwp", False), ("보고서_보완본.hwp", False), ("보고서_재발급.hwp", False), ("보고서_재발행.hwp", False),
    ("보고서_final.hwp", False), ("보고서_ver2.hwp", False), ("보고서_rev3.hwp", False), ("보고서[1].hwp", False),
    ("보고서_최종본.hwp", False), ("보고서_사본.hwp", False), ("보고서_1차.hwp", False), ("보고서_20261014.hwp", False),
])
def test_only_the_lead_revision_words_make_the_same_document(name, same):
    assert (pipeline.revision_stem(name) == pipeline.revision_stem("보고서.hwpx")) is same, pipeline.revision_stem(name)


@pytest.mark.parametrize("a, b, same", [
    ("보험증권_2026-1-12.pdf", "보험증권_2026-11-2.pdf", False),   # reviewer A 5: both gave «보험증권2026112»
    ("보험증권_2026.1.12.pdf", "보험증권_20260112.pdf", True),      # one date written two ways
    ("보험증권_2026년 1월 12일.pdf", "보험증권_2026-01-12.pdf", True),
    ("행사계획서_1.2.hwp", "행사계획서_12.hwp", False),             # numeric separators stay
    ("행사계획서_1-2.hwp", "행사계획서_12.hwp", False),
    ("행사 계획서.hwp", "행사계획서.hwpx", True),                   # word separators go
])
def test_separators_and_dates_in_stems(a, b, same):
    assert (pipeline.revision_stem(a) == pipeline.revision_stem(b)) is same, (pipeline.revision_stem(a),
                                                                               pipeline.revision_stem(b))


def test_two_dates_never_hide_an_unreadable_certificate(home, monkeypatch, tmp_path):
    """reviewer A 5: «보험증권_2026-11-2.pdf» superseded the unreadable «보험증권_2026-1-12.pdf» through the stem collision."""
    annex, res = _supplement_over(monkeypatch, tmp_path, ANNEX_STATES["not read at all"], "보험증권_2026-1-12.pdf",
                                  "보험증권_2026-11-2.pdf", {"C-03"}, doc_type="insurance")
    assert res["new"]["supersedes"] != annex
    assert annex in {d["id"] for d in judge.unreadable_documents(res["cid"])}


# ---- J-8: group compounds (reviewer B 8, probe p7) ------------------------------------------------------------------------

@pytest.mark.parametrize("value", ["일반단체 가족단위 야외형", "일반단체·가족단위 야외형", "가족단위 / 일반단체 야외형",
                                   "일반단체 가족동반 야외형", "일반단체 가족참여 야외형", "일반단체 개인참여 야외형",
                                   "일반단체 개인신청 야외형", "일반단체 가족축제 야외형"])
def test_compounds_that_name_a_group_make_two_groups(value):
    assert extract.read_type_list(value) == ("unclear", []), value
    assert not judge.type_matches(extract.ticked_types(value), ["일반단체 야외형"])


@pytest.mark.parametrize("value", ["일반단체 야외형 (개인정보 수집 동의서 첨부)", "일반단체 야외형(가족관계증명서 첨부)",
                                   "일반단체 야외형 (개인별 준비물 안내)", "일반단체 야외형 (개인 정보 처리 동의)"])
def test_only_the_three_compounds_name_no_group(value):
    assert extract.read_type_list(value)[0] == "plain", value
    assert judge.type_matches(extract.ticked_types(value), ["일반단체 야외형"])


def test_a_named_group_compound_holds_the_office_items_end_to_end(home):
    use_table(rules_only=True)
    cid = store.create_case("2026-9954", "가상 범위", "test")
    add_doc(cid, "사용신청서.hwpx", "application", ["행사 유형: 일반단체 가족단위 야외형"], file_type="hwpx")
    _extract_and_judge(cid)
    scope = store.get_case(cid)["meta"]["scope"]
    assert scope["status"] == "unknown" and {"A-03", "B-03", "D-01", "D-02"} <= set(scope.get("held") or [])


# ---- J-9: audit name fields (reviewer B 9, probe p9) ----------------------------------------------------------------------

@pytest.mark.parametrize("action, detail, kept", [
    ("case.created", {"source": "김민수 참가자 천식 있음 야간 행사 제외 요청", "files": 1}, {"files": 1}),
    ("case.created", {"source": "김민수 참가자 천식 있음.진단서 참고 2026.10", "files": 1}, {"files": 1}),
    ("case.supplement", {"source": "가상 보완 폴더", "files": 2}, {"files": 2}),
    ("net.blocked", {"kind": "connect", "source": "python", "caller": "a참가자김민수천식있음:x", "at": "2026-11-03 10:00:00"},
     {"kind": "connect", "source": "python", "at": "2026-11-03 10:00:00"}),
    ("error", {"kind": "참가자에러Error"}, {}),
    ("error", {"kind": "SomethingFailed"}, {}),
    ("error", {"kind": "HTTP2Error"}, {}),
    ("eval.reviewer", {"name": "김민수. 천식 있음"}, {}),
    ("eval.reviewer", {"name": "김가상가상가상가상가상가상가상가상가상가상가"}, {}),            # 21 letters
    ("inbox.ingested", {"files": ["메모 2026.10"]}, {}),                                      # «.10» is no extension
])
def test_name_fields_outside_their_shapes_are_coded(action, detail, kept):
    got = store.sanitise_audit(action, detail)
    assert got == {**kept, "migrated": "scrubbed"}, got
    assert store._scrubbed(action, json.dumps(detail, ensure_ascii=False)) == got  # noqa: SLF001


@pytest.mark.parametrize("action, detail", [
    ("case.created", {"source": "제출서류_2026-0731.zip", "files": 3}),
    ("case.created", {"source": "가상 사례 · 제출서류_2026-0802.zip", "files": 2}),
    ("case.supplement", {"source": "추가제출_2026-0731.zip 외 2개", "files": 3}),
    ("net.blocked", {"kind": "connect", "source": "python", "caller": "docassist.llm:LLM.<locals>.post",
                     "at": "2026-11-03 10:00:00"}),
    ("error", {"kind": "UnicodeDecodeError"}), ("error", {"kind": "CaseBusy"}), ("error", {"kind": "TimeoutExpired"}),
    ("inbox.error", {"kind": "BadZipFile"}), ("judge.item_error", {"kind": "KordocUnavailable"}),
    ("error", {"kind": "HTTPStatusException"}),
    ("eval.reviewer", {"name": "김가상"}), ("eval.reviewer", {"name": "Kim Gasang"}), ("eval.reviewer", {"name": ""}),
])
def test_name_fields_in_their_shapes_pass(action, detail):
    assert store.sanitise_audit(action, detail) == detail
    assert store._scrubbed(action, json.dumps(detail, ensure_ascii=False)) is None  # noqa: SLF001


def test_a_v4_folder_runs_the_v5_migration(home):
    """reviewer B 9: the name-shaped values that an earlier revision's shapes kept are coded by the migration of a folder marked v4."""
    for action, detail in [("case.created", {"source": "김민수 참가자 천식 있음 야간 행사 제외 요청", "files": 1}),
                           ("net.blocked", {"kind": "connect", "source": "python", "caller": "a참가자김민수:x",
                                            "at": "2026-11-03 10:00:00"})]:
        store.execute("INSERT INTO audit(ts, actor, action, case_id, target, detail_json) VALUES (?,?,?,?,?,?)",
                      (store.now(), "system", action, "c_legacy", "t", json.dumps(detail, ensure_ascii=False)))
    store.execute("DELETE FROM store_meta")
    store.execute("INSERT INTO store_meta(key, value) VALUES ('audit_scrub_v4', '1')")
    store.init_db()
    shown = json.dumps([json.loads(r["detail_json"]) for r in store.rows(
        "SELECT detail_json FROM audit WHERE case_id='c_legacy' ORDER BY id")], ensure_ascii=False)
    assert "김민수" not in shown and shown.count("scrubbed") == 2
    assert store.row("SELECT 1 AS x FROM store_meta WHERE key=?", ("audit_scrub_v5",))


def test_the_program_s_own_exception_names_are_known():
    """Every exception class the program defines whose name does not end in «Error» or «Exception» is in
    models.EXCEPTION_CODES (read from the code, so a new class fails here before its audits are coded)."""
    names = set()
    for p in PKG.rglob("*.py"):
        for node in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ClassDef) and not node.name.startswith("_") and any(
                    re.search(r"Error|Exception|Exit|Refused|Busy|Unavailable|Blocked|Pending|Failed|URL|Offline$",
                              ast.unparse(base)) for base in node.bases):
                names.add(node.name)
    others = {n for n in names if not store._EXCEPTION_RE.match(n)}  # noqa: SLF001
    assert others and others <= models.EXCEPTION_CODES, others - models.EXCEPTION_CODES


def test_the_practice_label_is_one_constant():
    from docassist import review_log, routes_app

    assert review_log.PRACTICE_SOURCE_PREFIX == routes_app.SAMPLE_SOURCE_PREFIX == models.PRACTICE_SOURCE_PREFIX


# ---- «원본 확인함»: the files the pane lists are the files the button sends (reviewer B: the test read the source) --------

@pytest.mark.parametrize("n", [1, 3, 5])
def test_the_pane_renders_every_file_and_sends_exactly_those(client, n):
    """The real gate of a case with n unreadable files, rendered by text.js in node (the file the browser loads): every
    file is listed (three shown, the rest behind «더 보기»), and the body «원본 확인함» sends names exactly their ids."""
    from .test_d12e_guards import _run_text_js
    from .test_d12f_lifecycle import NAMES, _blocker, _unreadable_case

    cid, ids, view = _unreadable_case(client, NAMES[:n])
    b = _blocker(view)
    html, body = _run_text_js([["gateFiles", b["files"]], ["verifyBody", view["confirm_gate"], "unreadable",
                                                            view["input_rev"]]])
    listed = re.findall(r"<li>(.*?)</li>", html)
    assert listed == NAMES[:n]
    assert ("더 보기 (%d건)" % (n - 3) in html) is (n > 3) and html.count("<ul") == (2 if n > 3 else 1)
    assert body == {"doc_ids": ids, "rev": view["input_rev"]} and [f["id"] for f in b["files"]] == body["doc_ids"]
    r = client.post(f"/api/cases/{cid}/documents/verify", json=body)
    assert r.status_code == 200 and sorted(r.json()["verified"]) == sorted(ids)


# ---- version ------------------------------------------------------------------------------------------------------

def test_the_version_is_0_5_0_everywhere_it_is_recorded():
    """The program version moves; the parse revision, the audit migration and the unread-state revision stay
    (nothing stored has to be read or rewritten)."""
    assert __version__ == "0.5.0"
    assert re.search(r'^version = "0\.5\.0"$', (ROOT / "pyproject.toml").read_text(encoding="utf-8"), re.M)
    assert pipeline.PARSE_REV == 7 and store.AUDIT_SCRUB == "audit_scrub_v5" and rules.UNREAD_STATE_REV == 5
