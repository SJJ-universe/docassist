"""Export the hand-over documents (operations manual, validation report) to HWPX and PDF.

  python tools/export_docs.py                       # the manual -> next to its .md
  python tools/export_docs.py docs/manual/운영매뉴얼.md --out build/docs_export

HWPX comes from `kordoc generate` (preset 보고서), the format reviewers open in 한/글. The PDF is
printed from the same Markdown by headless Chromium (Playwright): kordoc's own PDF render cannot
split a table across pages in a generated document, so tables near a page end overlap the footer.
Development tool only; it is not part of the distribution.
"""

from __future__ import annotations

import argparse
import html
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

DEFAULT_DOCS = [ROOT / "docs" / "manual" / "운영매뉴얼.md"]

CSS = """
@page { size: A4; margin: 18mm 17mm 20mm 17mm; }
body { font-family: "Malgun Gothic", "맑은 고딕", sans-serif; font-size: 10.5pt; line-height: 1.6;
       color: #1b1f27; word-break: keep-all; }
h1 { font-size: 19pt; border-top: 2px solid #1b1f27; border-bottom: 2px solid #1b1f27; padding: 8px 0;
     text-align: center; margin: 0 0 14px; }
h2 { font-size: 14pt; border-bottom: 1.5px solid #1b3a6b; padding-bottom: 3px; margin: 22px 0 10px;
     color: #1b3a6b; break-after: avoid; }
h3 { font-size: 11.5pt; margin: 16px 0 6px; break-after: avoid; }
blockquote { margin: 0 0 14px; padding: 8px 12px; border: 1px solid #8a9bb8; background: #eef2f9; }
blockquote p { margin: 2px 0; }
table { border-collapse: collapse; width: 100%; margin: 8px 0 12px; font-size: 9.5pt; }
thead { display: table-header-group; }
tr { break-inside: avoid; }
th, td { border: 1px solid #9aa3b2; padding: 4px 6px; vertical-align: top; text-align: left; }
th { background: #e4e9f2; }
code { font-family: Consolas, "Malgun Gothic", monospace; font-size: 9pt; background: #f2f3f5; padding: 0 2px; }
pre { background: #f2f3f5; padding: 8px; white-space: pre-wrap; font-size: 9pt; }
ul, ol { margin: 4px 0 8px; padding-left: 22px; }
li { margin: 2px 0; }
"""

FOOTER = ('<div style="width:100%;font-size:8pt;color:#555;text-align:center;font-family:Malgun Gothic,sans-serif">'
          '- <span class="pageNumber"></span> -</div>')


def to_html(md_text: str, title: str) -> str:
    import markdown

    # tab_length=2: the documents nest sub-items by two spaces (GitHub style), not four
    body = markdown.markdown(md_text, extensions=["tables", "sane_lists", "fenced_code"], tab_length=2)
    return (f"<!doctype html><html lang='ko'><head><meta charset='utf-8'><title>{html.escape(title)}</title>"
            f"<style>{CSS}</style></head><body>{body}</body></html>")


def export_pdf(md_path: Path, pdf_path: Path) -> Path:
    from playwright.sync_api import sync_playwright

    text = md_path.read_text(encoding="utf-8")
    page_html = to_html(text, md_path.stem)
    with sync_playwright() as p:
        browser = p.chromium.launch(args=["--disable-background-networking", "--no-first-run"])
        try:
            page = browser.new_page()
            page.set_content(page_html, wait_until="load")
            page.pdf(path=str(pdf_path), format="A4", print_background=True, display_header_footer=True,
                     header_template="<div></div>", footer_template=FOOTER,
                     margin={"top": "18mm", "bottom": "20mm", "left": "17mm", "right": "17mm"})
        finally:
            browser.close()
    return pdf_path


def export_hwpx(md_path: Path, hwpx_path: Path) -> Path:
    from docassist import kordoc_bridge

    return kordoc_bridge.generate_hwpx(md_path.read_text(encoding="utf-8"), hwpx_path, preset="보고서")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="운영 매뉴얼(또는 고른 Markdown 문서)을 HWPX·PDF로 내보내기")
    ap.add_argument("docs", nargs="*", help="Markdown 파일 (기본: 운영매뉴얼)")
    ap.add_argument("--out", help="저장 폴더 (기본: 원본 옆)")
    args = ap.parse_args(argv)
    docs = [Path(d) for d in args.docs]
    if not docs:  # a default document that is not written yet is passed over, with a line saying so
        for d in DEFAULT_DOCS:
            if d.is_file():
                docs.append(d)
            else:
                print(f"{d.name}: 파일이 아직 없어 건너뜁니다 ({d.relative_to(ROOT)})")
    for md in docs:
        out = Path(args.out) if args.out else md.parent
        out.mkdir(parents=True, exist_ok=True)
        h = export_hwpx(md, out / f"{md.stem}.hwpx")
        p = export_pdf(md, out / f"{md.stem}.pdf")
        print(f"{md.name}: {h.name} {h.stat().st_size // 1024}KB · {p.name} {p.stat().st_size // 1024}KB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
