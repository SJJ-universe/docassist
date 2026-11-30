"""Exercise the kordoc CLI the way DocAssist uses it, against one node_modules tree.

Used by tools/build_dist.py twice: once on the original vendor tree and once on the pruned,
staged copy. Both runs must succeed and give the same parse results, otherwise pruning removed
something the product needs.

Scenarios (all inputs are fictional samples or generated here):
  parse     HWPX x2, text PDF x2, scanned PDF (needs OCR, --ocr-lines), PNG image (OCR), DOCX, XLSX
            in one call with --jobs 2, exactly like kordoc_bridge.parse_many
  generate  Markdown -> HWPX (opinion export)
  render    HWPX -> PDF through Edge (opinion export), HWPX -> PNG
  compare   PDF vs supplement PDF (supplement re-review)
  models    `kordoc models --status` sees the PP-OCR models under KORDOC_MODEL_CACHE
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import time
import zipfile
from pathlib import Path
from typing import Any

EDGE_DEFAULT = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"

_DOCX_FILES = {
    "[Content_Types].xml": (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        "</Types>"
    ),
    "_rels/.rels": (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="word/document.xml"/></Relationships>'
    ),
    "word/document.xml": (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
        "<w:p><w:r><w:t>가상 행사계획서 시험 문서</w:t></w:r></w:p>"
        "<w:p><w:r><w:t>참가 인원: 120명</w:t></w:r></w:p>"
        "</w:body></w:document>"
    ),
}

_XLSX_FILES = {
    "[Content_Types].xml": (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        "</Types>"
    ),
    "_rels/.rels": (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="xl/workbook.xml"/></Relationships>'
    ),
    "xl/workbook.xml": (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<sheets><sheet name="배치표" sheetId="1" r:id="rId1"/></sheets></workbook>'
    ),
    "xl/_rels/workbook.xml.rels": (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
        'Target="worksheets/sheet1.xml"/></Relationships>'
    ),
    "xl/worksheets/sheet1.xml": (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
        '<row r="1"><c r="A1" t="inlineStr"><is><t>운영요원</t></is></c>'
        '<c r="B1" t="inlineStr"><is><t>인원</t></is></c></row>'
        '<row r="2"><c r="A2" t="inlineStr"><is><t>가상 운영요원</t></is></c><c r="B2"><v>5</v></c></row>'
        "</sheetData></worksheet>"
    ),
}


def _write_ooxml(path: Path, files: dict[str, str]) -> Path:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, text in files.items():
            z.writestr(name, text)
    return path


def _env(model_cache: Path | None, extra: dict[str, str] | None = None) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.upper().endswith("_PROXY")}
    env["KORDOC_OFFLINE"] = "1"
    env["NO_UPDATE_NOTIFIER"] = "1"
    if model_cache is not None:
        env["KORDOC_MODEL_CACHE"] = str(model_cache)
    env.update(extra or {})
    return env


def _run(node: Path, cli: Path, args: list[str], env: dict[str, str], preload: Path | None,
         timeout: int = 600) -> subprocess.CompletedProcess:
    cmd = [str(node)]
    if preload is not None:
        cmd += ["--require", str(preload)]
    cmd += [str(cli), *args]
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          env=env, timeout=timeout)


def _digest(data: dict[str, Any]) -> dict[str, Any]:
    """Comparable summary of one parse result (text of every block, OCR line count)."""
    texts = []
    for b in data.get("blocks", []):
        if b.get("table"):
            texts.append("|".join((c or {}).get("text", "") for r in b["table"].get("cells", []) for c in r))
        else:
            texts.append(b.get("text") or "")
    ocr_lines = sum(len(p.get("lines", [])) for p in data.get("ocrLines") or [])
    joined = "\n".join(texts)
    return {"success": bool(data.get("success")), "blocks": len(texts), "ocr_lines": ocr_lines,
            "sha": hashlib.sha256(joined.encode("utf-8")).hexdigest()[:16], "text": joined}


def run_checks(node: Path, cli: Path, samples_dir: Path, workdir: Path, model_cache: Path | None = None,
               edge: str | None = EDGE_DEFAULT, preload: Path | None = None,
               extra_env: dict[str, str] | None = None) -> dict[str, Any]:
    """Run every scenario. Returns {"ok": bool, "checks": {...}, "digests": {...}, "errors": [...]}."""
    work = Path(workdir)
    if work.exists():
        shutil.rmtree(work)
    (work / "in").mkdir(parents=True)
    env = _env(model_cache, extra_env)
    errors: list[str] = []
    checks: dict[str, Any] = {}
    timings: dict[str, float] = {}

    # the first example case and its supplement, as samples/make_samples.py leaves them under _work
    work_dirs = sorted(p for p in (samples_dir / "_work").glob("*2026-0731_*") if p.is_dir())
    src = next((p for p in work_dirs if p.name.startswith("2026-0731_")), samples_dir / "_work" / "2026-0731")
    supp = next((p for p in work_dirs if not p.name.startswith("2026-0731_")), samples_dir / "_work" / "supplement")
    if not src.is_dir() or not supp.is_dir():
        raise FileNotFoundError(f"sample work folders missing under {samples_dir} (run python -m samples.make_samples)")

    # inputs under ASCII names, as kordoc_bridge.parse_many stages them
    names = {
        "hwpx_app": src / "사용신청서.hwpx", "hwpx_plan": src / "행사계획서.hwpx",
        "pdf_staff": src / "운영요원배치표.pdf", "pdf_ins": src / "보험가입증명서.pdf",
        "pdf_scan": src / "행사일정표.pdf",
    }
    staged: dict[str, Path] = {}
    for key, p in names.items():
        dst = work / "in" / f"{key}{p.suffix}"
        shutil.copyfile(p, dst)
        staged[key] = dst

    # render HWPX -> PNG (kordoc renderer) and use it as an image upload for OCR
    t = time.perf_counter()
    png = work / "in" / "img_app.png"
    r = _run(node, cli, ["render", str(staged["hwpx_app"]), "--format", "png", "-o", str(png), "--silent"], env, preload)
    timings["render_png"] = round(time.perf_counter() - t, 2)
    checks["render_png"] = r.returncode == 0 and png.exists() and png.read_bytes()[:4] == b"\x89PNG"
    if not checks["render_png"]:
        errors.append(f"render png failed: {r.stderr.strip()[-400:]}")
    else:
        staged["img_app"] = png
    staged["docx"] = _write_ooxml(work / "in" / "office_doc.docx", _DOCX_FILES)
    staged["xlsx"] = _write_ooxml(work / "in" / "office_sheet.xlsx", _XLSX_FILES)

    # parse everything in one call, like kordoc_bridge.parse_many
    out = work / "out"
    out.mkdir()
    t = time.perf_counter()
    r = _run(node, cli, [*(str(p) for p in staged.values()), "--format", "json", "--ocr-lines", "-d", str(out),
                         "--jobs", "2"], env, preload)
    timings["parse"] = round(time.perf_counter() - t, 2)
    digests: dict[str, Any] = {}
    for key, p in staged.items():
        j = out / f"{p.stem}.json"
        if not j.exists():
            errors.append(f"parse produced no result for {key}: {r.stderr.strip()[-300:]}")
            continue
        d = _digest(json.loads(j.read_text(encoding="utf-8")))
        digests[key] = d
        if not d["success"] or not d["blocks"]:
            errors.append(f"parse of {key} failed or empty")
    checks["parse"] = len(digests) == len(staged) and all(d["success"] and d["blocks"] for d in digests.values())
    scan = digests.get("pdf_scan", {})
    checks["ocr_scanned_pdf"] = scan.get("ocr_lines", 0) > 0
    if not checks["ocr_scanned_pdf"]:
        errors.append("scanned PDF page was not recognised (OCR models or onnxruntime missing)")
    img = digests.get("img_app", {})
    checks["ocr_image"] = img.get("ocr_lines", 0) > 0
    if not checks["ocr_image"]:
        errors.append("PNG image was not recognised (sharp or OCR missing)")
    checks["docx"] = "120명" in digests.get("docx", {}).get("text", "")
    checks["xlsx"] = "가상 운영요원" in digests.get("xlsx", {}).get("text", "")
    for k in ("docx", "xlsx"):
        if not checks[k]:
            errors.append(f"{k} text missing")

    # generate Markdown -> HWPX
    md = work / "opinion.md"
    md.write_text("# 검토 의견 (가상 사례)\n\n- [보완 요청 1] 교육 이수 확인서를 제출하세요.\n", encoding="utf-8")
    hwpx = work / "opinion.hwpx"
    t = time.perf_counter()
    r = _run(node, cli, ["generate", str(md), "--preset", "보고서", "-o", str(hwpx)], env, preload)
    timings["generate"] = round(time.perf_counter() - t, 2)
    checks["generate"] = r.returncode == 0 and hwpx.exists() and zipfile.is_zipfile(hwpx)
    if not checks["generate"]:
        errors.append(f"generate failed: {r.stderr.strip()[-400:]}")

    # render HWPX -> PDF through Edge
    if edge and Path(edge).exists() and checks["generate"]:
        pdf = work / "opinion.pdf"
        t = time.perf_counter()
        r = _run(node, cli, ["render", str(hwpx), "--format", "pdf", "-o", str(pdf), "--browser", edge, "--silent"],
                 env, preload)
        timings["render_pdf"] = round(time.perf_counter() - t, 2)
        checks["render_pdf"] = r.returncode == 0 and pdf.exists() and pdf.read_bytes()[:5] == b"%PDF-"
        if not checks["render_pdf"]:
            errors.append(f"render pdf failed: {r.stderr.strip()[-400:]}")
    else:
        checks["render_pdf"] = None  # Edge missing on this PC: not checked

    # compare original vs supplement
    t = time.perf_counter()
    r = _run(node, cli, ["compare", str(src / "운영요원배치표.pdf"), str(supp / "운영요원배치표_수정.pdf"), "--json"],
             env, preload)
    timings["compare"] = round(time.perf_counter() - t, 2)
    try:
        cmp = json.loads(r.stdout)
        checks["compare"] = r.returncode in (0, 1) and isinstance(cmp, dict)
    except json.JSONDecodeError:
        checks["compare"] = False
    if not checks["compare"]:
        errors.append(f"compare failed: {r.stderr.strip()[-400:]}")

    # OCR model status through KORDOC_MODEL_CACHE
    if model_cache is not None:
        r = _run(node, cli, ["models", "--status"], env, preload)
        try:
            groups = {g["group"]: g for g in json.loads(r.stdout)}
            checks["models"] = bool(groups.get("ppocr", {}).get("allReady"))
        except (json.JSONDecodeError, KeyError, TypeError):
            checks["models"] = False
        if not checks["models"]:
            errors.append("kordoc models --status does not see the bundled PP-OCR models")

    ok = all(v is not False for v in checks.values()) and not errors
    for d in digests.values():
        d.pop("text", None)
    return {"ok": ok, "checks": checks, "digests": digests, "timings": timings, "errors": errors}
