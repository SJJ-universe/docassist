"""Static checks of the extension: the content script cannot press buttons or send forms, the manifest asks
only for what it needs, and the extension talks only to this PC."""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXT = ROOT / "extension"
MOCK = ROOT / "docassist" / "web" / "mock"
PAIRING_JS = ROOT / "docassist" / "web" / "js" / "pairing.js"


def _manifest() -> dict:
    # Chromium accepts // comments in manifest.json (used for the host-permission note)
    text = "\n".join(line for line in (EXT / "manifest.json").read_text(encoding="utf-8").splitlines()
                     if not line.strip().startswith("//"))
    return json.loads(text)


def test_content_script_never_presses_buttons_or_sends_forms():
    src = (EXT / "content.js").read_text(encoding="utf-8")
    for forbidden in (".click(", "submit(", "requestSubmit(", "dispatchEvent(new MouseEvent",
                      "MouseEvent", "PointerEvent", "KeyboardEvent", '"click"', "'click'", ".submit", "form.action"):
        assert forbidden not in src, f"content.js must not contain {forbidden!r}"
    # the only events it fires are input and change
    fired = set(re.findall(r'new Event\("([a-z]+)"', src))
    assert fired == {"input", "change"}
    assert src.count("dispatchEvent(") == 2
    # protected controls are refused by type, autocomplete and wording
    for word in ("password", "checkbox", "submit", "로그인", "동의", "current-password", "one-time-code"):
        assert word in src


def test_side_panel_does_not_drive_page_buttons_either():
    for name in ("sidepanel.js", "background.js"):
        src = (EXT / name).read_text(encoding="utf-8")
        for forbidden in (".click(", "requestSubmit(", ".submit(", "MouseEvent", "PointerEvent"):
            assert forbidden not in src, f"{name} must not contain {forbidden!r}"


def test_manifest_is_mv3_with_minimal_permissions():
    m = _manifest()
    assert m["manifest_version"] == 3
    assert m["side_panel"]["default_path"] == "sidepanel.html"
    assert set(m["permissions"]) <= {"sidePanel", "storage", "scripting", "activeTab", "tabs"}
    assert set(m["permissions"]) == {"sidePanel", "storage", "scripting"}
    assert m["host_permissions"] == ["http://127.0.0.1/*"]
    assert "content_scripts" not in m                 # injected on demand only, never on every page
    assert "externally_connectable" not in m and "web_accessible_resources" not in m
    for rel in [m["side_panel"]["default_path"], m["background"]["service_worker"], *m["icons"].values()]:
        assert (EXT / rel).is_file(), rel
    # no other host anywhere in the file, comments included
    raw = (EXT / "manifest.json").read_text(encoding="utf-8")
    assert set(re.findall(r"https?://([^/\s\"*]+)", raw)) == {"127.0.0.1"}
    assert m["version"] == "0.2.0" and "서류 검토 보조" in m["description"]


def test_extension_and_mock_talk_only_to_this_pc():
    files = [*EXT.glob("*.js"), *EXT.glob("*.html"), *EXT.glob("*.css"), *MOCK.glob("*"), PAIRING_JS]
    for p in files:
        src = p.read_text(encoding="utf-8")
        for host in re.findall(r"https?://([^/\s\"'`<>:]+)", src):
            assert host in ("127.0.0.1", "localhost"), f"{p.name} mentions {host}"


EMOJI = re.compile("[\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0001F000-\U0001F2FF️]")


def test_ui_text_rules():
    files = [*EXT.glob("*.js"), *EXT.glob("*.html"), *EXT.glob("*.css"), EXT / "README.md", EXT / "manifest.json",
             *MOCK.glob("*"), PAIRING_JS]
    for p in files:
        src = p.read_text(encoding="utf-8")
        assert not EMOJI.search(src), f"decorative emoji in {p.name}"
        assert "가 아니라" not in src and "대신" not in src, f"avoid contrast framing in {p.name}"
    for p in (EXT / "sidepanel.html", EXT / "sidepanel.js"):
        src = p.read_text(encoding="utf-8")
        assert "제출 버튼은 담당자 직접" in src or p.suffix == ".js"
    html = (EXT / "sidepanel.html").read_text(encoding="utf-8")
    for label in ("불러오기", "값 추출", "칸 짝짓기", "채우기", "채움", "확인 필요", "빈칸", "첨부 없음"):
        assert label in html
    assert "화면 칸 채우기" in (EXT / "sidepanel.js").read_text(encoding="utf-8")
