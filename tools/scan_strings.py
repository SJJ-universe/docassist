"""Distribution string scan (배포본 문자열 점검): every URL, host name and IP address inside a folder or
a PyInstaller one-file exe, classified and explained.

    python tools/scan_strings.py <folder|DocAssist.exe> [--out DIR] [--label NAME]

Method (an idea borrowed from Docufinder Lite's distribution check; no code reused): read every file,
pull printable ASCII and UTF-16LE strings, and find URLs (http, https, ws, wss, ftp), dotted host
names and IPv4 literals. Archives are opened and scanned member by member: zip-based files (zip,
hwpx, docx, whl, ...), the CArchive of a PyInstaller one-file exe and its embedded PYZ module archive
(PyInstaller.archive.readers).

Classes
  loopback    127.0.0.0/8, ::1, localhost, 0.0.0.0                                            ok
  namespace   XML/schema namespace identifiers (w3.org, openxmlformats, hancom hwpml, purl.org)  ok
  docs        documentation, licence, signing-certificate and example links; strings found only in
              README/LICENSE/source maps/type declarations/tests/package.json or in files for another
              operating system                                                                ok
  network     a code path that can open a connection: each one is listed with why it never runs here
  unknown     «확인 필요»: a link inside code with an unknown host; listed for a person, not a failure

Writes 배포본_문자열점검_<label>_<yyyymmdd_HHMM>.md + .json (Korean) into --out (default: current folder).
"""

from __future__ import annotations

import argparse
import bisect
import io
import ipaddress
import json
import os
import re
import sys
import time
import zipfile
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

MIN_LEN = 6
ZIP_EXT = {".zip", ".hwpx", ".docx", ".xlsx", ".pptx", ".whl", ".jar", ".epub", ".odt", ".nupkg", ".vsix"}
TEXT_EXT = {".js", ".cjs", ".mjs", ".ts", ".mts", ".cts", ".json", ".md", ".markdown", ".txt", ".map", ".css",
            ".html", ".htm", ".yml", ".yaml", ".xml", ".py", ".pyi", ".cfg", ".toml", ".ini", ".svg", ".csv", ".pdl", ""}

URL_RE = re.compile(rb"(?:https?|wss?|ftp)://(?:[A-Za-z0-9\-._~%!$&*+,;=:@]+|\[[0-9A-Fa-f:.]+\](?::\d+)?)"
                    rb"(?:/[^\s\"'<>`\\\x00-\x1f\x7f-\xff)\]}|^]*)?")
# host names as they appear in real addresses (used to drop fragments such as "www.a" or "www.css" in binaries)
KNOWN_TLDS = {
    "com", "net", "org", "io", "ai", "dev", "app", "co", "kr", "jp", "cn", "de", "fr", "uk", "us", "ru", "be", "nl",
    "se", "no", "fi", "dk", "ch", "at", "it", "es", "pt", "pl", "cz", "hu", "gr", "tr", "il", "in", "au", "nz", "ca",
    "br", "mx", "ar", "cl", "za", "sg", "hk", "tw", "vn", "th", "my", "id", "ph", "eu", "info", "biz", "me", "tv",
    "cc", "ly", "gl", "sh", "so", "to", "xyz", "site", "page", "cloud", "edu", "gov", "mil", "int", "ms", "ws", "fm",
    "gg", "is", "la", "ac", "new", "guru", "tech", "online", "store", "blog", "news", "link", "live", "one", "top",
    "pro", "es", "ie", "lt", "lv", "ee", "ua", "ro", "bg", "sk", "si", "hr", "rs", "lu", "cat", "museum", "aero",
}
TLDS = ("com", "net", "org", "io", "ai", "dev", "app", "kr", "cloud", "gov", "edu")
# bare host names: 3+ labels of 2+ characters, a common TLD, not part of a longer dotted chain
HOST_RE = re.compile(rb"(?<![A-Za-z0-9\-_.@/$])((?:[a-z0-9][a-z0-9\-]{0,61}[a-z0-9]\.){2,}(?:" +
                     "|".join(TLDS).encode() + rb"))(?![A-Za-z0-9\-_(.])")
IP_RE = re.compile(rb"(?<![0-9.A-Za-z_])((?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)(?:\.(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)){3})"
                   rb"(?![0-9.A-Za-z_])")
U16_RE = re.compile(rb"(?:[\x20-\x7e]\x00){%d,}" % MIN_LEN)
JS_WORDS = {"this", "self", "window", "module", "exports", "process", "options", "opts", "props", "state", "config",
            "data", "item", "node", "util", "utils", "lib", "src", "test", "spec", "prototype", "default"}

# ---- classification tables ----------------------------------------------------------------------------

NAMESPACE_HOSTS = {
    "www.w3.org", "w3.org", "schemas.openxmlformats.org", "purl.org", "purl.oclc.org", "schemas.microsoft.com",
    "ns.adobe.com", "www.hancom.co.kr", "hancom.co.kr", "schemas.xmlsoap.org", "xml.org", "www.xml.org",
    "relaxng.org", "docbook.org", "www.idpf.org", "json-schema.org", "ns.google.com", "xmlns.com", "www.opengis.net",
    "iptc.org", "ns.useplus.org", "www.npes.org", "www.aiim.org", "www.daisy.org", "schema.org",
    "openoffice.org", "www.openoffice.org", "xml.apache.org", "java.sun.com", "xmlns.oracle.com", "www.wapforum.org",
    "uri.etsi.org", "www.topografix.com", "ns.microsoft.com", "iiif.io", "www.saxproject.org", "xml.org",
    "type.googleapis.com", "type.googleprod.com", "ns.apple.com", "www.color.org", "www.iec.ch", "www.srgb.com",
    "www.freedesktop.org", "freedesktop.org", "www.npes.org", "cipa.jp", "www.exif.org",
}
DOC_HOSTS = {
    "github.com", "www.github.com", "gist.github.com", "opensource.org", "www.opensource.org", "www.apache.org",
    "apache.org", "www.gnu.org", "gnu.org", "spdx.org", "creativecommons.org", "nodejs.org", "www.npmjs.com",
    "npmjs.com", "www.npmjs.org", "npm.im", "tc39.es", "www.unicode.org", "unicode.org", "www.ecma-international.org",
    "tools.ietf.org", "datatracker.ietf.org", "www.rfc-editor.org", "www.ietf.org", "stackoverflow.com",
    "docs.python.org", "www.python.org", "python.org", "bugs.python.org", "peps.python.org", "pptr.dev", "v8.dev",
    "go.microsoft.com", "aka.ms", "www.khronos.org", "registry.khronos.org", "llvm.org", "www.boost.org",
    "www.json.org", "json.org", "yaml.org", "www.typescriptlang.org", "eslint.org", "babeljs.io", "expressjs.com",
    "hono.dev", "zod.dev", "ajv.js.org", "modelcontextprotocol.io", "semver.org", "keepachangelog.com", "mths.be",
    "feross.org", "sindresorhus.com", "www.sheetjs.com", "sheetjs.com", "docs.sheetjs.com", "git.sheetjs.com",
    "fastapi.tiangolo.com", "www.starlette.io", "www.uvicorn.org", "pydantic.dev", "errors.pydantic.dev",
    "www.python-httpx.org", "pyinstaller.org", "www.pyinstaller.org", "pypi.org", "www.sqlite.org", "sqlite.org",
    "www.openssl.org", "openssl.org", "curl.se", "zlib.net", "www.zlib.net", "www.freetype.org", "libpng.org",
    "www.libpng.org", "pdfium.googlesource.com", "chromium.googlesource.com", "dawn.googlesource.com",
    "source.chromium.org", "cs.chromium.org", "bugs.chromium.org", "crbug.com", "crrev.com", "crsrc.org",
    "issues.chromium.org", "www.chromium.org", "developer.chrome.com", "chromestatus.com", "goo.gle", "web.dev",
    "ggml.ai", "arxiv.org", "pytorch.org", "numpy.org", "docs.scipy.org", "www.tensorflow.org", "ieeexplore.ieee.org",
    "papers.nips.cc", "www.opencompute.org", "onnxruntime.ai", "opencollective.com", "tidelift.com", "twitter.com",
    "x.com", "unpkg.com", "www.iana.org", "spec.commonmark.org", "commonmark.org", "drafts.csswg.org", "openid.net",
    "spec.openapis.org", "fidoalliance.org", "www.webmproject.org", "ffmpeg.org", "trac.ffmpeg.org", "highlightjs.org",
    "www.libvips.org", "sharp.pixelplumbing.com", "emscripten.org", "searchfox.org", "fedoraproject.org",
    "no-color.org", "developers.cloudflare.com", "docs.google.com", "code.google.com", "www.google.com", "google.com",
    "www.delorie.com", "eprints.soton.ac.uk", "pcsclite.apdu.fr", "jsperf.com", "es5.github.io", "lodash.com",
    "underscorejs.org", "momentjs.com", "www.mozilla.org", "mozilla.org", "developer.mozilla.org", "en.wikipedia.org",
    "github.blog", "nvd.nist.gov", "cve.mitre.org", "www.ascendercorp.com", "scripts.sil.org", "openfontlicense.org",
    "fonts.google.com", "www.microsoft.com", "learn.microsoft.com", "docs.microsoft.com", "msdn.microsoft.com",
    "support.microsoft.com", "developer.nvidia.com", "docs.nvidia.com", "www.nvidia.com", "bit.ly", "tinyurl.com",
    "www.openmprtl.org", "openmp.llvm.org", "www.openmp.org", "mathiasbynens.be", "serverfault.com",
    "unix.stackexchange.com", "superuser.com", "www.cl.cam.ac.uk", "source.icu-project.org", "bugs.webkit.org",
    "www.cairographics.org", "bitbucket.org", "www.bluetooth.com", "usb.org", "spec.modelcontextprotocol.io",
}
DOC_SUFFIXES = (".github.io", ".readthedocs.io", ".wikipedia.org", ".mozilla.org", ".w3.org", ".spec.whatwg.org",
                ".python.org", ".nvidia.com", ".ietf.org", ".mintlify.app", ".gitbook.io", ".netlify.app",
                ".vercel.app", ".medium.com", ".substack.com", ".blogspot.com", ".googlesource.com")
EXAMPLE_HOSTS = {"example.com", "example.org", "example.net", "foo.com", "bar.com", "abc.com", "test.com",
                 "domain.com", "mydomain.com", "yourdomain.com", "host.com", "site.com", "bbc.com", "baz.com"}
CERT_MARKERS = ("digicert.com", "verisign.com", "symcb.com", "symcd.com", "globalsign.com", "globalsign.net",
                "sectigo.com", "usertrust.com", "comodoca.com", "entrust.net", "thawte.com", "geotrust.com",
                "letsencrypt.org", "lencr.org", "identrust.com", "ssl.com", "certum.pl", "godaddy.com", "starfieldtech.com")
# Network-capable code paths: why each one never runs in DocAssist (Korean, shown in the report).
NETWORK_HOSTS: dict[str, str] = {
    "huggingface.co": "모델 내려받기 주소. kordoc(OCR·수식 모델 setup)과 llama.cpp(-hf, --hf-repo)에 있는 기능입니다. "
                      "kordoc은 KORDOC_OFFLINE=1과 node 차단 장치로 막혀 있고, llama-server에는 내려받기 옵션을 넘기지 않습니다.",
    "hf.co": "Hugging Face 짧은 주소(모델 내려받기). 위와 같이 쓰지 않습니다.",
    "cdn-lfs.huggingface.co": "Hugging Face 파일 저장소(모델 내려받기). 쓰지 않습니다.",
    "cdn-lfs.hf.co": "Hugging Face 파일 저장소(모델 내려받기). 쓰지 않습니다.",
    "storage.googleapis.com": "puppeteer 브라우저 내려받기(@puppeteer/browsers install). kordoc은 설치된 Edge를 --browser로 지정해 쓰므로 실행되지 않습니다.",
    "googlechromelabs.github.io": "puppeteer 브라우저 판 목록 조회(설치 명령 전용). 실행되지 않습니다.",
    "edgedl.me.gvt1.com": "puppeteer 브라우저 내려받기(설치 명령 전용). 실행되지 않습니다.",
    "archive.mozilla.org": "puppeteer Firefox 내려받기(설치 명령 전용). 실행되지 않습니다.",
    "download-installer.cdn.mozilla.net": "puppeteer Firefox 내려받기(설치 명령 전용). 실행되지 않습니다.",
    "product-details.mozilla.org": "puppeteer Firefox 판 조회(설치 명령 전용). 실행되지 않습니다.",
    "registry.npmjs.org": "npm 패키지 저장소(package-lock.json 등). 배포본은 미리 설치된 vendor 폴더만 쓰며 설치 명령을 실행하지 않습니다.",
    "cdn.jsdelivr.net": "pdfium 브라우저용 묶음(@hyzyla/pdfium/browser/cdn)의 WebAssembly 내려받기 주소와 README 링크. "
                        "kordoc은 node용 묶음(같이 설치된 wasm)을 불러오므로 실행되지 않고, 시도하더라도 node 차단 장치가 막습니다.",
    "auth.docker.io": "llama.cpp의 Docker Hub 모델 내려받기(-dr/--docker-repo). 이 옵션을 넘기지 않고, 앱이 LLAMA_ARG_OFFLINE=1로 내려받기를 끕니다.",
    "registry-1.docker.io": "llama.cpp의 Docker Hub 모델 내려받기(-dr/--docker-repo). 위와 같이 쓰지 않습니다.",
    "llama.app": "llama.cpp 모델 목록 주소(llama.exe·웹 화면용). 앱은 llama-server만 --no-webui로 띄우고 모델 목록 기능을 쓰지 않습니다.",
    "api.nuget.org": "onnxruntime-node 설치 스크립트(npm install 때만 실행). 배포본은 설치 명령을 실행하지 않습니다.",
    "aiinfra.pkgs.visualstudio.com": "onnxruntime-node 설치 스크립트(nightly 패키지, npm install 때만). 실행되지 않습니다.",
    "raw.githubusercontent.com": "GitHub 원본 파일 주소. 라이브러리 안의 내려받기·문서 코드이며 앱이 부르지 않습니다.",
    "objects.githubusercontent.com": "GitHub 내려받기 주소. 앱이 부르지 않습니다.",
    "api.github.com": "GitHub API. 라이브러리의 갱신 확인·문서 코드이며 앱이 부르지 않습니다.",
    "api.openai.com": "외부 AI API 기본값·예시(라이브러리·도움말). 앱은 127.0.0.1의 판정 모델만 부르며 다른 주소는 llm.py가 거부합니다.",
    "api.anthropic.com": "외부 AI API 예시 주소. 앱은 쓰지 않습니다.",
    "files.pythonhosted.org": "Python 패키지 저장소(pip). 배포본은 설치 명령을 실행하지 않습니다.",
    "upload.pypi.org": "Python 패키지 올리기 주소. 쓰지 않습니다.",
    "sentry.io": "오류 보고 서비스 주소(라이브러리 선택 기능). 쓰지 않습니다.",
    "dl.google.com": "Google 내려받기 주소(라이브러리 기능). 쓰지 않습니다.",
    "clients2.google.com": "Chromium 확장·갱신 주소(브라우저 코드). 문서 엔진은 Edge를 갱신·확장 기능 없이 띄웁니다.",
    "update.googleapis.com": "Chromium 구성요소 갱신 주소. Edge 실행 시 --disable-component-update로 끕니다.",
    "1.1.1.1": "자가점검이 일부러 접속을 시도하는 대상(netguard.PROBE_ADDR). 항상 프로그램 안에서 차단됩니다. "
               "다른 라이브러리에서는 공개 DNS 서버 기본값·예시로 쓰입니다.",
    "8.8.8.8": "공개 DNS 서버 주소(라이브러리 기본값·예시). 앱의 이름 조회는 차단 장치가 막습니다.",
    "8.8.4.4": "공개 DNS 서버 주소(라이브러리 기본값·예시). 앱의 이름 조회는 차단 장치가 막습니다.",
    "1.0.0.1": "공개 DNS 서버 주소(라이브러리 기본값·예시). 앱의 이름 조회는 차단 장치가 막습니다.",
    "9.9.9.9": "공개 DNS 서버 주소(라이브러리 기본값·예시). 앱의 이름 조회는 차단 장치가 막습니다.",
}
NETWORK_SUFFIXES = {".huggingface.co": "huggingface.co", ".hf.co": "hf.co"}
DOC_PATH_RE = re.compile(r"/(?:docs?|wiki|blob|tree|issues|pull|commit|spec|specs|articles?|reference|manual|guide|"
                         r"guides|help|faq|blog|posts?|learn|tutorial|api-reference|license|licenses|rfc\d*)(?:[/#.?]|$)"
                         r"|\.(?:html?|md|pdf|txt)(?:$|[#?])|#", re.I)
LLAMA_DOWNLOAD_FLAGS = ("-hf", "--hf-repo", "-hff", "--hf-file", "-hfv", "--hf-repo-v", "-hffv", "--hf-file-v",
                        "-mu", "--model-url", "-dr", "--docker-repo", "--hf-token", "-hft", "--rpc")
CLASS_KO = {"loopback": "이 PC(루프백)", "namespace": "XML 이름공간", "docs": "문서·라이선스 링크",
            "network": "통신 기능 코드", "unknown": "확인 필요"}
CONTEXT_KO = {"doc": "문서 파일", "test": "시험 코드", "other_os": "다른 운영체제용 파일", "pkg": "package.json",
              "font": "글꼴 파일", "code": "코드", "binary": "실행 파일"}


def llama_flags() -> list[str]:
    """The exact arguments DocAssist gives llama-server (docassist/model_server.py)."""
    return ["-m", "<models\\*.gguf>", "--host", "127.0.0.1", "--port", "<8081>", "-ngl", "<99|0>", "-c", "<4096>",
            "--alias", "local-judge", "--no-webui", "-np", "1", "[--device none]"]


@dataclass
class Finding:
    value: str
    kind: str  # url | host | ip
    host: str
    cls: str = "unknown"
    note: str = ""
    count: int = 0
    files: dict[str, int] = field(default_factory=dict)
    contexts: set[str] = field(default_factory=set)


def file_context(name: str) -> str:
    """Where a string sits: doc | test | other_os | pkg | font | code | binary."""
    low = name.lower().replace("\\", "/")
    base = low.rsplit("/", 1)[-1]
    if re.search(r"/(?:darwin|linux|macos|android|ios|freebsd)[-/_]|[-_](?:darwin|linux|macos)[-_.]", low) or \
            base.endswith((".dylib", ".so")) or re.search(r"\.so\.\d", base):
        return "other_os"
    if re.search(r"/(?:tests?|__tests__|spec|specs|fixtures|examples?|benchmarks?|bench)/", low) or \
            re.search(r"\.(?:test|spec)\.[cm]?[jt]sx?$", base):
        return "test"
    if base == "package.json" or base.endswith(".pdl"):
        return "pkg"
    if base.endswith((".ttf", ".otf", ".woff", ".woff2", ".pfb", ".afm")):
        return "font"
    if base.endswith((".md", ".markdown", ".txt", ".map", ".d.ts", ".d.mts", ".d.cts", ".rst", ".html", ".htm")) or \
            base.split(".")[0] in ("license", "licence", "notice", "readme", "changelog", "history", "authors",
                                   "contributing", "third_party", "copying", "security"):
        return "doc"
    ext = os.path.splitext(base)[1]
    return "code" if ext in TEXT_EXT else "binary"


def classify_host(host: str, url: str = "", contexts: set[str] | None = None) -> tuple[str, str]:
    contexts = contexts or {"code"}
    h = host.lower().strip("[]").rstrip(".")
    if h in ("localhost", "0.0.0.0", "::1", "::") or h.endswith(".localhost"):
        return "loopback", ""
    try:
        ip = ipaddress.ip_address(h)
    except ValueError:
        ip = None
    if ip is not None:
        if ip.is_loopback or ip.is_unspecified:
            return "loopback", ""
        if h in NETWORK_HOSTS:
            return "network", NETWORK_HOSTS[h]
        if ip.is_private or ip.is_link_local:
            return "docs", "사설망 주소 표기(설정 예시·문서). 앱은 이 주소로 연결하지 않습니다(차단 장치가 거부)."
        if any(ip in ipaddress.ip_network(n) for n in ("192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24")):
            return "docs", "문서용 예시 주소(RFC 5737)."
        if ip.is_multicast or ip.is_reserved:
            return "docs", "예약·멀티캐스트 주소 표기."
        if max(int(x) for x in h.split(".")) < 10:
            return "docs", "번호 표기(목차·판 번호)로 보이는 문자열."
        if contexts <= {"doc", "test", "other_os", "pkg", "font"}:
            return "docs", f"{'·'.join(CONTEXT_KO[c] for c in sorted(contexts))} 안의 표기."
        return "unknown", "공개 IP 표기. 앱이 이 주소로 연결하지 않음을 차단 장치가 보장합니다(연결 전 거부)."
    if h in NAMESPACE_HOSTS or (url and h.endswith(".org") and re.match(r"https?://[^/]+/(?:\d{4}/)?(?:xml|xmlns|ns|schema|xsl)", url)):
        return "namespace", ""
    if h in NETWORK_HOSTS:
        return "network", NETWORK_HOSTS[h]
    for suf, key in NETWORK_SUFFIXES.items():
        if h.endswith(suf):
            return "network", NETWORK_HOSTS[key]
    if url and "/releases/download/" in url:
        return "network", "GitHub 릴리스 내려받기 주소(라이브러리 설치 코드). 앱이 부르지 않습니다."
    if any(h == m or h.endswith("." + m) for m in CERT_MARKERS) or (h.endswith("microsoft.com") and url and "/pki" in url) \
            or h.startswith(("crl.", "crl3.", "crl4.", "ocsp.", "cacerts.")):
        return "docs", "코드 서명 정보(폐기 목록·발급자 주소). 앱이 부르지 않습니다."
    if h in EXAMPLE_HOSTS or "example" in h.split(".") or h.endswith((".test", ".invalid")):
        return "docs", "예시 도메인."
    if h in DOC_HOSTS or h.endswith(DOC_SUFFIXES):
        return "docs", ""
    if contexts <= {"doc", "test", "other_os", "pkg", "font"}:
        return "docs", f"{'·'.join(CONTEXT_KO[c] for c in sorted(contexts))} 안의 링크."
    if url and DOC_PATH_RE.search(url.split("://", 1)[1].split("/", 1)[-1] if "/" in url.split("://", 1)[1] else ""):
        return "docs", "문서 형태의 주소(설명·오류 문구 안의 링크로 보임)."
    return "unknown", ""


# ---- extraction ---------------------------------------------------------------------------------------

def _clean_host(host: str) -> str:
    h = host.lower()
    m = re.match(r"^(.*\.(?:com|net|org|io|kr|ai|dev|app|edu|gov))\d+$", h)  # DER bytes after a cert URL
    return m.group(1) if m else h


LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9\-]*[a-z0-9])?$")


def plausible_host(host: str, binary: bool) -> bool:
    """A real-looking host name (or IP). Binaries are full of fragments like "www.a" or "www.css"."""
    if host == "localhost" or ":" in host:
        return True
    labels = host.split(".")
    if len(labels) < 2 or not all(LABEL_RE.match(x) for x in labels):
        return False
    if all(x.isdigit() for x in labels):
        return len(labels) == 4
    tld = labels[-1]
    return tld.isalpha() and len(tld) >= 2 and (not binary or tld in KNOWN_TLDS)


def _inside(spans: list[tuple[int, int]], pos: int) -> bool:
    i = bisect.bisect_right(spans, (pos, float("inf"))) - 1
    return i >= 0 and spans[i][0] <= pos < spans[i][1]


def scan_bytes(data: bytes, binary: bool) -> Iterator[tuple[str, str, str]]:
    """Yield (kind, value, host) for every URL, host and IP literal in `data`."""
    chunks = [data]
    if binary:
        chunks.append(b"\n".join(m.group(0).decode("utf-16-le", "replace").encode("ascii", "replace")
                                 for m in U16_RE.finditer(data)))
    for chunk in chunks:
        url_spans: list[tuple[int, int]] = []
        for m in URL_RE.finditer(chunk):
            raw = m.group(0).rstrip(b".,;:'\")]}*")
            url = raw.decode("ascii", "replace")
            hostport = url.split("://", 1)[1].split("/", 1)[0].rsplit("@", 1)[-1]
            host = hostport[1:hostport.index("]")] if hostport.startswith("[") and "]" in hostport \
                else hostport.split(":", 1)[0]
            host = _clean_host(host)
            if not host or not plausible_host(host, binary):
                continue
            url_spans.append(m.span())
            yield "url", url[:300], host
        for m in HOST_RE.finditer(chunk):
            if _inside(url_spans, m.start()):
                continue
            host = m.group(1).decode("ascii")
            if host.split(".", 1)[0] in JS_WORDS or not plausible_host(host, binary):
                continue
            # in source text a bare host name is a string literal; anything else is a property chain
            if not binary and chunk[m.start() - 1:m.start()] not in (b'"', b"'", b"`"):
                continue
            yield "host", host, host
        for m in IP_RE.finditer(chunk):
            if _inside(url_spans, m.start()):
                continue
            ctx = chunk[max(0, m.start() - 12):m.start()].lower()
            ip = m.group(1).decode("ascii")
            if re.search(rb"(?:version|ver|v|@|=\"|/)\s*$", ctx) or (ip.endswith(".0.0") and not ip.startswith(("0.", "127."))):
                continue  # version-like (1.2.0.0, v4.22.16.1, @1.2.3.4)
            yield "ip", ip, ip


def is_binary(name: str, head: bytes) -> bool:
    ext = os.path.splitext(name.lower())[1]
    return not (ext in TEXT_EXT and b"\x00" not in head[:4096])


def iter_members(path: Path) -> Iterator[tuple[str, bytes]]:
    """(display name, bytes) for a file and, for archives, each member inside it."""
    try:
        data = path.read_bytes()
    except OSError:
        return
    yield str(path), data
    yield from _expand(str(path), path, data)


def _expand(name: str, path: Path | None, data: bytes, depth: int = 0) -> Iterator[tuple[str, bytes]]:
    if depth > 3:
        return
    ext = os.path.splitext(name.lower())[1]
    if ext in ZIP_EXT or (data[:4] == b"PK\x03\x04" and ext not in TEXT_EXT):
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                for info in z.infolist():
                    if info.is_dir() or info.file_size > 300 * 1024 * 1024:
                        continue
                    sub = z.read(info)
                    sub_name = f"{name}!{info.filename}"
                    yield sub_name, sub
                    yield from _expand(sub_name, None, sub, depth + 1)
        except (zipfile.BadZipFile, OSError, RuntimeError, NotImplementedError, EOFError):
            pass
    if path is not None and ext == ".exe" and b"MEI\x0c\x0b\x0a\x0b\x0e" in data[-(1 << 20):]:
        yield from _pyinstaller(name, path)


def _pyinstaller(name: str, path: Path) -> Iterator[tuple[str, bytes]]:
    """Members of a PyInstaller one-file exe: CArchive entries and every module of the embedded PYZ."""
    try:
        from PyInstaller.archive.readers import CArchiveReader
    except ImportError:  # pragma: no cover - pyinstaller missing
        return
    try:
        arch = CArchiveReader(str(path))
    except Exception:  # noqa: BLE001 - not a PyInstaller archive after all
        return
    for entry, toc_entry in arch.toc.items():
        typecode = toc_entry[-1]
        try:
            if typecode == "z":
                pyz = arch.open_embedded_archive(entry)
                for mod in pyz.toc:
                    try:
                        blob = pyz.extract(mod, raw=True)
                    except Exception:  # noqa: BLE001
                        continue
                    if blob:
                        yield f"{name}!{entry}!{mod}.pyc", blob
                continue
            blob = arch.extract(entry)
        except Exception:  # noqa: BLE001 - one unreadable entry must not stop the scan
            continue
        if blob:
            sub_name = f"{name}!{entry}"
            yield sub_name, blob
            yield from _expand(sub_name, None, blob, 1)


def iter_files(target: Path) -> Iterator[Path]:
    if target.is_file():
        yield target
        return
    for root, dirs, files in os.walk(target):
        dirs[:] = [d for d in dirs if d not in (".git", "__pycache__")]
        for f in sorted(files):
            yield Path(root) / f


def scan(target: Path) -> dict[str, Any]:
    t0 = time.time()
    rel_to = target if target.is_dir() else target.parent
    findings: dict[tuple[str, str], Finding] = {}
    n_files = n_members = total = 0
    for path in iter_files(target):
        n_files += 1
        for name, data in iter_members(path):
            n_members += 1
            total += len(data)
            outer, _, inner = name.partition("!")
            try:
                shown = str(Path(outer).relative_to(rel_to)) + (f"!{inner}" if inner else "")
            except ValueError:
                shown = name
            ctx = file_context(name.split("!")[-1] if inner else name)
            for kind, value, host in scan_bytes(data, is_binary(name, data[:4096])):
                key = (kind, value.split("?", 1)[0][:200] if kind == "url" else value)
                f = findings.get(key)
                if f is None:
                    f = findings[key] = Finding(value=key[1], kind=kind, host=host)
                f.count += 1
                f.files[shown] = f.files.get(shown, 0) + 1
                f.contexts.add(ctx)
    for f in findings.values():
        f.cls, f.note = classify_host(f.host, f.value if f.kind == "url" else "", f.contexts)
    return {"target": str(target), "files": n_files, "members": n_members, "bytes": total,
            "seconds": round(time.time() - t0, 1), "findings": findings}


# ---- report -------------------------------------------------------------------------------------------

RANK = ["loopback", "namespace", "docs", "unknown", "network"]


def summarize(result: dict[str, Any]) -> dict[str, Any]:
    by_class: dict[str, dict[str, int]] = defaultdict(lambda: {"unique": 0, "count": 0})
    hosts: dict[str, dict[str, Any]] = {}
    for f in result["findings"].values():
        by_class[f.cls]["unique"] += 1
        by_class[f.cls]["count"] += f.count
        h = hosts.setdefault(f.host, {"host": f.host, "cls": f.cls, "note": f.note, "count": 0, "files": {},
                                      "examples": [], "by_cls": defaultdict(int)})
        if RANK.index(f.cls) > RANK.index(h["cls"]):  # the most cautious class wins for a host
            h["cls"], h["note"], h["examples"] = f.cls, f.note, []
        h["by_cls"][f.cls] += f.count
        h["count"] += f.count
        for k, v in f.files.items():
            h["files"][k] = h["files"].get(k, 0) + v
        if len(h["examples"]) < 3 and f.kind == "url" and f.cls == h["cls"]:
            h["examples"].append(f.value[:160])
    host_counts: dict[str, int] = defaultdict(int)
    for h in hosts.values():
        host_counts[h["cls"]] += 1
        rest = h["count"] - h["by_cls"].get(h["cls"], 0)
        if rest and h["cls"] in ("network", "unknown"):
            h["note"] = (h["note"] + " " if h["note"] else "") + f"(같은 호스트의 나머지 {rest}건은 문서·이름공간 링크)"
        h["by_cls"] = dict(h["by_cls"])
    return {"by_class": dict(by_class), "host_counts": dict(host_counts),
            "hosts": sorted(hosts.values(), key=lambda h: (RANK.index(h["cls"]), -h["count"], h["host"]))}


def _files_text(files: dict[str, int], n: int = 2) -> str:
    items = sorted(files.items(), key=lambda kv: -kv[1])
    shown = ", ".join(f"`{k[-90:]}`" for k, _ in items[:n])
    return shown + (f" 외 {len(items) - n}곳" if len(items) > n else "")


def render_markdown(result: dict[str, Any], summary: dict[str, Any], label: str) -> str:
    L = [f"# 배포본 문자열 점검 · {label}", ""]
    L.append(f"- 대상: `{result['target']}`")
    L.append(f"- 파일 {result['files']}개 · 압축 안쪽까지 {result['members']}개 항목 · "
             f"{result['bytes'] / 1e6:.1f}MB · {result['seconds']}초")
    L.append("- 방법: 모든 파일의 ASCII·UTF-16 문자열에서 URL·호스트 이름·IP 주소를 찾아 분류했습니다. "
             "zip·hwpx 같은 압축 파일과 PyInstaller 단일 실행 파일(내장 묶음·PYZ 모듈)은 안쪽까지 열어 봤습니다.")
    L += ["", "## 분류별 개수", "", "| 분류 | 호스트 | 고유 주소 | 나온 횟수 | 판정 |", "|---|---|---|---|---|"]
    verdict = {"loopback": "정상", "namespace": "정상(통신 아님)", "docs": "정상(문서)", "network": "설명 있음(아래)",
               "unknown": "확인 필요(실패 아님)"}
    for cls in ("loopback", "namespace", "docs", "network", "unknown"):
        c = summary["by_class"].get(cls, {"unique": 0, "count": 0})
        L.append(f"| {CLASS_KO[cls]} | {summary['host_counts'].get(cls, 0)} | {c['unique']} | {c['count']} | {verdict[cls]} |")
    for cls, title in (("network", "통신 기능 코드 (실행되지 않는 이유)"), ("unknown", "확인 필요"),
                       ("docs", "문서·라이선스 링크")):
        rows = [h for h in summary["hosts"] if h["cls"] == cls]
        L += ["", f"## {title} · 호스트 {len(rows)}개", ""]
        if not rows:
            L.append("없음")
            continue
        L += ["| 호스트 | 나온 횟수 | 파일 | 설명 |", "|---|---|---|---|"]
        for h in rows:
            ex = f" 예: `{h['examples'][0][:100]}`" if cls == "unknown" and h["examples"] else ""
            L.append(f"| `{h['host']}` | {h['count']} | {_files_text(h['files'])} | {(h['note'] or '') + ex} |")
    L += ["", "## 판정 모델 서버(llama-server)에 넘기는 인자", "",
          "`llama-server " + " ".join(llama_flags()) + "`", "",
          "내려받기·원격 연결 옵션(" + ", ".join(f"`{f}`" for f in LLAMA_DOWNLOAD_FLAGS) + ")은 넘기지 않습니다. "
          "앱은 시작할 때 프록시 환경 변수와 내려받기를 일으키는 LLAMA_ARG_* 환경 변수를 지우고, "
          "LLAMA_ARG_OFFLINE=1(llama-server --offline: 네트워크 접근 금지)을 설정해 llama-server가 물려받게 합니다.",
          "", "## 결론", ""]
    n_net = summary["host_counts"].get("network", 0)
    n_unknown = summary["host_counts"].get("unknown", 0)
    L.append(f"통신 기능 코드 호스트 {n_net}개는 모두 설명이 있고 앱이 실행하지 않습니다. "
             + (f"확인 필요 호스트 {n_unknown}개는 사람이 한 번 살펴볼 목록입니다(실패 아님). "
                "이 주소들도 실행 중에는 차단 장치가 연결 전에 막습니다." if n_unknown else "확인 필요 항목은 없습니다."))
    L.append("")
    return "\n".join(L)


def to_json(result: dict[str, Any], summary: dict[str, Any]) -> dict[str, Any]:
    return {"target": result["target"], "files": result["files"], "members": result["members"], "bytes": result["bytes"],
            "seconds": result["seconds"], "by_class": summary["by_class"], "host_counts": summary["host_counts"],
            "hosts": [{**h, "files": dict(sorted(h["files"].items(), key=lambda kv: -kv[1])[:20])}
                      for h in summary["hosts"]],
            "llama_server_args": llama_flags()}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="배포본 문자열 점검(외부 주소)")
    ap.add_argument("target", help="폴더 또는 DocAssist.exe")
    ap.add_argument("--out", default=".")
    ap.add_argument("--label", default="")
    args = ap.parse_args(argv)
    target = Path(args.target)
    if not target.exists():
        print("점검할 폴더나 파일을 찾지 못했습니다. 경로를 확인하세요.")
        return 2
    label = args.label or target.name
    result = scan(target)
    summary = summarize(result)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M")
    safe = re.sub(r"[^\w.\-가-힣]+", "_", label)
    md = out / f"배포본_문자열점검_{safe}_{stamp}.md"
    md.write_text(render_markdown(result, summary, label), encoding="utf-8")
    (out / f"배포본_문자열점검_{safe}_{stamp}.json").write_text(
        json.dumps(to_json(result, summary), ensure_ascii=False, indent=2), encoding="utf-8")
    hc = summary["host_counts"]
    print("호스트 · " + " · ".join(f"{CLASS_KO[c]} {hc.get(c, 0)}" for c in CLASS_KO))
    print(f"보고서: {md}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
