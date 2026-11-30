"""Building blocks for tools/build_dist.py (kept separate so tests can import them).

Nothing here touches the network. Every function works on local paths only.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import struct
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

# ---------------------------------------------------------------------------------------------
# Python runtime requirements
# ---------------------------------------------------------------------------------------------

# never installed into the build venv, never bundled
DENY_PYTHON = {"pymupdf", "fitz", "pymupdfb", "pytest", "playwright", "pyinstaller"}
FORBIDDEN_BUNDLE_RE = re.compile(r"(fitz|pymupdf|mupdf)", re.I)


def runtime_requirements(req_file: Path) -> list[str]:
    """Pinned runtime lines of requirements.txt: everything before the «# Development» header,
    minus the deny list (PyMuPDF/pytest/playwright are dev-only and never bundled)."""
    out: list[str] = []
    for raw in Path(req_file).read_text(encoding="utf-8").splitlines():
        stripped = raw.strip()
        if stripped.lower().startswith("# development"):
            break
        line = stripped.split("#", 1)[0].strip()
        if not line:
            continue
        name = re.split(r"[=<>!~\[ ;]", line, maxsplit=1)[0].strip().lower()
        if name in DENY_PYTHON:
            continue
        out.append(line)
    return out


def forbidden_entries(names: Iterable[str]) -> list[str]:
    """Bundle entries that look like PyMuPDF/MuPDF (AGPL) and must never ship."""
    return sorted({n for n in names if FORBIDDEN_BUNDLE_RE.search(n)})


# ---------------------------------------------------------------------------------------------
# node_modules pruning
# ---------------------------------------------------------------------------------------------

KEEP_NAME_RE = re.compile(r"^(licen[cs]e|notice|third[_-]?party|copying|patents|thirdpartynotices)", re.I)
DROP_DIRS = {"test", "tests", "__tests__", "example", "examples", "docs", "doc", ".github", "benchmark",
             "benchmarks", "bench", "coverage", "man", ".vscode", ".idea"}
DROP_SUFFIXES = (".map", ".d.ts", ".d.mts", ".d.cts", ".ts", ".mts", ".cts", ".tsbuildinfo", ".md",
                 ".markdown", ".flow", ".gyp", ".gypi", ".cc", ".cpp", ".c", ".h", ".hpp", ".log")
DROP_NAMES = {".npmignore", ".eslintrc", ".eslintrc.js", ".eslintrc.json", ".editorconfig", ".travis.yml",
              ".prettierrc", ".jshintrc", ".nycrc", "makefile", "gulpfile.js", "gruntfile.js", "tsconfig.json",
              ".gitattributes", ".gitignore"}
DOC_STEMS = {"changelog", "history", "readme", "authors", "contributors", "code_of_conduct", "contributing",
             "security", "upgrading", "migrating"}
DOC_EXTS = {"", ".md", ".txt", ".markdown", ".rst", ".html"}

# packages kordoc declares that DocAssist never loads (MCP server, formula OCR, WebAssembly sharp)
NODE_EXCLUDE = {"@modelcontextprotocol/sdk", "@huggingface/tokenizers", "@img/sharp-wasm32"}
# DirectML / WebGPU helpers of onnxruntime: kordoc runs ONNX on the CPU execution provider only
ONNX_GPU_DLLS = {"directml.dll", "dxcompiler.dll", "dxil.dll"}
# files that carry third-party license tables and must survive pruning (relative to the package)
EXTRA_NOTICES = {"@img/sharp-win32-x64": ["README.md"]}  # libvips and its dependencies


def read_package(pkg_dir: Path) -> dict[str, Any] | None:
    pj = Path(pkg_dir) / "package.json"
    try:
        data = json.loads(pj.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) and data.get("name") else None


def package_dirs(nm_root: Path) -> list[Path]:
    """Every installed package root under a node_modules tree, nested ones included."""
    out: list[Path] = []

    def scan(nm: Path) -> None:
        if not nm.is_dir():
            return
        for entry in sorted(nm.iterdir()):
            if not entry.is_dir() or entry.name.startswith("."):
                continue
            if entry.name.startswith("@"):
                for sub in sorted(entry.iterdir()):
                    if sub.is_dir() and read_package(sub):
                        out.append(sub)
                        scan(sub / "node_modules")
            elif read_package(entry):
                out.append(entry)
                scan(entry / "node_modules")

    scan(Path(nm_root))
    return out


def resolve_dependency(nm_root: Path, from_dir: Path, name: str) -> Path | None:
    """Node's lookup: <dir>/node_modules/<name> for the package dir and each ancestor, ending with
    the tree root itself."""
    nm_root = Path(nm_root).resolve()
    top = nm_root.parent
    cur = Path(from_dir).resolve()
    while True:
        if cur == top:
            cand = nm_root / name
        elif cur.name != "node_modules":
            cand = cur / "node_modules" / name
        else:
            cand = None
        if cand is not None and read_package(cand):
            return cand
        if cur == top or cur.parent == cur:
            return None
        cur = cur.parent


def dependency_closure(nm_root: Path, roots: Iterable[str], exclude: Iterable[str] = ()) -> set[Path]:
    """Package dirs reachable from `roots` through dependencies, optionalDependencies and installed
    peerDependencies, never entering an excluded package."""
    nm_root = Path(nm_root).resolve()
    excl = set(exclude)
    seen: set[Path] = set()
    todo = [nm_root / r for r in roots if r not in excl]
    while todo:
        d = todo.pop().resolve()
        if d in seen:
            continue
        pkg = read_package(d)
        if not pkg:
            continue
        seen.add(d)
        names: set[str] = set()
        for key in ("dependencies", "optionalDependencies", "peerDependencies"):
            names.update((pkg.get(key) or {}).keys())
        for n in sorted(names - excl):
            dep = resolve_dependency(nm_root, d, n)
            if dep is not None and dep.resolve() not in seen:
                todo.append(dep)
    return seen


def _keep_file(pkg_name: str, rel: Path, drop_onnx_gpu: bool) -> bool:
    """rel is relative to the package root."""
    parts = [p.lower() for p in rel.parts]
    name = parts[-1]
    if len(parts) == 1 and name == "package.json":
        return True
    if rel.as_posix() in EXTRA_NOTICES.get(pkg_name, ()):
        return True
    if KEEP_NAME_RE.match(name):
        return True
    if any(p in DROP_DIRS for p in parts[:-1]):
        return False
    stem, ext = os.path.splitext(name)
    if name in DROP_NAMES or (stem in DOC_STEMS and ext in DOC_EXTS):
        return False
    if name.endswith(DROP_SUFFIXES):
        return False
    if pkg_name == "onnxruntime-node" and parts[0] == "bin":
        # bin/napi-v6/<platform>/<arch>/...: Windows x64 only
        if len(parts) >= 4 and (parts[2] != "win32" or parts[3] != "x64"):
            return False
        if drop_onnx_gpu and name in ONNX_GPU_DLLS:
            return False
    if pkg_name == "pdfjs-dist":
        # kordoc imports legacy/build/pdf.mjs and pdf.worker.mjs only; keep fonts and cmaps
        if parts[0] in ("build", "web", "image_decoders", "types"):
            return False
        if parts[0] == "legacy" and (len(parts) < 3 or parts[1] != "build"):
            return False
        if name.endswith(".min.mjs") or "sandbox" in name:
            return False
    if pkg_name == "kordoc" and parts[0] == "dist" and name.endswith(".cjs"):
        return False  # CommonJS build for library users; the CLI is ESM
    return True


@dataclass
class PruneStats:
    packages: int = 0
    dropped_packages: list[str] = field(default_factory=list)
    files: int = 0
    bytes: int = 0
    source_files: int = 0
    source_bytes: int = 0


def prune_node_modules(src_root: Path, dst_root: Path, roots: Iterable[str] = ("kordoc", "puppeteer-core"),
                       exclude: Iterable[str] = NODE_EXCLUDE, drop_onnx_gpu: bool = True) -> PruneStats:
    """Copy only what the product needs from src_root (a node_modules folder) to dst_root."""
    src_root, dst_root = Path(src_root).resolve(), Path(dst_root)
    keep = dependency_closure(src_root, roots, exclude)
    stats = PruneStats()
    all_pkgs = package_dirs(src_root)
    for pkg_dir in all_pkgs:
        pkg_dir = pkg_dir.resolve()
        pkg = read_package(pkg_dir) or {}
        files = [p for p in pkg_dir.rglob("*") if p.is_file() and "node_modules" not in p.relative_to(pkg_dir).parts]
        stats.source_files += len(files)
        stats.source_bytes += sum(p.stat().st_size for p in files)
        if pkg_dir not in keep:
            stats.dropped_packages.append(str(pkg_dir.relative_to(src_root)).replace("\\", "/"))
            continue
        stats.packages += 1
        for f in files:
            rel = f.relative_to(pkg_dir)
            if not _keep_file(pkg.get("name", ""), rel, drop_onnx_gpu):
                continue
            dst = dst_root / pkg_dir.relative_to(src_root) / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(f, dst)
            stats.files += 1
            stats.bytes += dst.stat().st_size
    return stats


# ---------------------------------------------------------------------------------------------
# llama.cpp pruning (PE import walk)
# ---------------------------------------------------------------------------------------------

def pe_imports(path: Path) -> list[str]:
    """DLL names imported by a PE file (normal and delay-load import tables)."""
    data = Path(path).read_bytes()
    if data[:2] != b"MZ":
        return []
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    if data[pe:pe + 4] != b"PE\0\0":
        return []
    n_sections = struct.unpack_from("<H", data, pe + 6)[0]
    opt_size = struct.unpack_from("<H", data, pe + 20)[0]
    opt = pe + 24
    magic = struct.unpack_from("<H", data, opt)[0]
    dd = opt + (112 if magic == 0x20B else 96)  # data directories (PE32+ / PE32)
    sections = []
    sec = opt + opt_size
    for i in range(n_sections):
        off = sec + 40 * i
        vsize, va, rsize, raw = struct.unpack_from("<IIII", data, off + 8)
        sections.append((va, max(vsize, rsize), raw))

    def rva2off(rva: int) -> int | None:
        for va, size, raw in sections:
            if va <= rva < va + size:
                return raw + (rva - va)
        return None

    def cstr(off: int) -> str:
        end = data.index(b"\0", off)
        return data[off:end].decode("ascii", "replace")

    names: list[str] = []
    for idx, entry_size, name_field in ((1, 20, 12), (13, 32, 4)):  # import table, delay import table
        rva, size = struct.unpack_from("<II", data, dd + 8 * idx)
        off = rva2off(rva) if rva else None
        if off is None:
            continue
        while off + entry_size <= len(data):
            raw_entry = data[off:off + entry_size]
            if not any(raw_entry):
                break
            name_rva = struct.unpack_from("<I", data, off + name_field)[0]
            noff = rva2off(name_rva)
            if noff is not None:
                names.append(cstr(noff))
            off += entry_size
    return names


LLAMA_KEEP_EXTRA_RE = re.compile(r"^(ggml-.*\.dll|licen[cs]e.*|.*license.*)$", re.I)
LLAMA_DROP = {"ggml-rpc.dll", "ggml-rpc-server.exe"}


def prune_llama(src_dir: Path, dst_dir: Path, server: str = "llama-server.exe") -> dict[str, Any]:
    """Copy llama-server.exe, every ggml backend DLL (loaded at run time) and what they import."""
    src_dir, dst_dir = Path(src_dir), Path(dst_dir)
    present = {p.name.lower(): p for p in src_dir.iterdir() if p.is_file()}
    if server.lower() not in present:
        raise FileNotFoundError(f"{server} not found in {src_dir}")
    keep = {server.lower()}
    keep |= {n for n in present if LLAMA_KEEP_EXTRA_RE.match(n) and n not in LLAMA_DROP}
    todo = [n for n in keep if n.endswith((".exe", ".dll"))]
    while todo:
        n = todo.pop()
        for dep in pe_imports(present[n]):
            d = dep.lower()
            if d in present and d not in keep and d not in LLAMA_DROP:
                keep.add(d)
                todo.append(d)
    dst_dir.mkdir(parents=True, exist_ok=True)
    total = 0
    for n in sorted(keep):
        shutil.copy2(present[n], dst_dir / present[n].name)
        total += present[n].stat().st_size
    return {"files": sorted(present[n].name for n in keep), "bytes": total,
            "dropped": sorted(present[n].name for n in present if n not in keep)}


# ---------------------------------------------------------------------------------------------
# License scan
# ---------------------------------------------------------------------------------------------

PERMISSIVE = {
    "MIT", "ISC", "BSD-2-CLAUSE", "BSD-3-CLAUSE", "APACHE-2.0", "0BSD", "ZLIB", "CC0-1.0", "PYTHON-2.0",
    "PSF-2.0", "UNLICENSE", "BLUEOAK-1.0.0", "MPL-2.0", "CC-BY-4.0", "BSD-3-CLAUSE-CLEAR", "HPND", "MIT-CMU",
    "APACHE-2.0 WITH LLVM-EXCEPTION", "BSL-1.0",  # BSL-1.0 = Boost Software License (permissive)
}
FORBIDDEN_RE = re.compile(r"\b(A?GPL|LGPL|SSPL|BUSL|BSL-1\.1|BUSINESS SOURCE)", re.I)

CLASSIFIER_SPDX = {
    "MIT License": "MIT",
    "Apache Software License": "Apache-2.0",
    "BSD License": "BSD-3-Clause",
    "ISC License (ISCL)": "ISC",
    "Python Software Foundation License": "PSF-2.0",
    "Mozilla Public License 2.0 (MPL 2.0)": "MPL-2.0",
    "The Unlicense (Unlicense)": "Unlicense",
}
LICENSE_TEXT_SPDX = [  # free-text License: fields -> SPDX
    (re.compile(r"^\s*MIT\b", re.I), "MIT"),
    (re.compile(r"Apache(?: License)?,? (?:Version )?2\.0", re.I), "Apache-2.0"),
    (re.compile(r"^\s*BSD[- ]3", re.I), "BSD-3-Clause"),
    (re.compile(r"^\s*BSD[- ]2", re.I), "BSD-2-Clause"),
    (re.compile(r"^\s*(Mozilla Public License 2\.0|MPL[- ]2\.0)", re.I), "MPL-2.0"),
    (re.compile(r"^\s*ISC\b", re.I), "ISC"),
]


def _split_top(expr: str, op: str) -> list[str]:
    """Split an SPDX expression on a top-level operator (outside parentheses)."""
    parts, depth, cur = [], 0, []
    tokens = re.split(r"(\(|\)|\s+)", expr)
    for t in tokens:
        if not t or t.isspace():
            cur.append(" ")
            continue
        if t == "(":
            depth += 1
        elif t == ")":
            depth -= 1
        if depth == 0 and t.upper() == op:
            parts.append("".join(cur).strip())
            cur = []
            continue
        cur.append(t)
    parts.append("".join(cur).strip())
    return [p for p in parts if p]


def _strip_parens(expr: str) -> str:
    expr = expr.strip()
    while expr.startswith("(") and expr.endswith(")"):
        depth = 0
        for i, ch in enumerate(expr):
            depth += ch == "("
            depth -= ch == ")"
            if depth == 0 and i < len(expr) - 1:
                return expr
        expr = expr[1:-1].strip()
    return expr


def license_verdict(expr: str | None) -> tuple[bool, str]:
    """(acceptable, chosen license). OR picks the first acceptable alternative; AND needs every part."""
    if not expr or not str(expr).strip():
        return False, "UNKNOWN"
    expr = _strip_parens(str(expr))
    alts = _split_top(expr, "OR")
    if len(alts) > 1:
        for a in alts:
            ok, chosen = license_verdict(a)
            if ok:
                return True, chosen
        return False, expr
    parts = _split_top(expr, "AND")
    if len(parts) > 1:
        oks = [license_verdict(p) for p in parts]
        return all(o for o, _ in oks), " AND ".join(c for _, c in oks)
    one = expr.strip()
    if FORBIDDEN_RE.search(one) and one.upper() != "BSL-1.0":
        return False, one
    return (one.upper() in PERMISSIVE), one


def python_dist_license(meta: dict[str, Any]) -> str:
    """Best SPDX-ish license of a Python distribution from its metadata dict."""
    if meta.get("license_expression"):
        return meta["license_expression"]
    text = (meta.get("license") or "").strip()
    if text and len(text) < 80:
        for rx, spdx in LICENSE_TEXT_SPDX:
            if rx.search(text):
                return spdx
        return text
    for c in meta.get("classifiers") or []:
        if c.startswith("License :: OSI Approved :: "):
            name = c.split("::")[-1].strip()
            if name in CLASSIFIER_SPDX:
                return CLASSIFIER_SPDX[name]
    if text:
        for rx, spdx in LICENSE_TEXT_SPDX:
            if rx.search(text[:400]):
                return spdx
    return ""


def node_license(pkg: dict[str, Any]) -> str:
    lic = pkg.get("license")
    if isinstance(lic, dict):
        lic = lic.get("type")
    if not lic and isinstance(pkg.get("licenses"), list):
        types = [x.get("type") if isinstance(x, dict) else str(x) for x in pkg["licenses"]]
        lic = " OR ".join(t for t in types if t)
    return str(lic or "")


@dataclass
class Component:
    kind: str           # node | python | binary | model | data
    name: str
    version: str
    license: str
    files: list[Path] = field(default_factory=list)  # license/notice texts to copy
    note: str = ""
    ok: bool = True
    allowlisted: str = ""


def license_files_in(d: Path) -> list[Path]:
    return sorted(p for p in Path(d).iterdir() if p.is_file() and KEEP_NAME_RE.match(p.name))


def scan_node(nm_root: Path, extra_texts: dict[str, list[Path]] | None = None) -> list[Component]:
    comps = []
    for d in package_dirs(nm_root):
        pkg = read_package(d) or {}
        files = license_files_in(d) + [d / f for f in EXTRA_NOTICES.get(pkg["name"], []) if (d / f).is_file()]
        files += (extra_texts or {}).get(pkg["name"], [])
        comps.append(Component("node", pkg["name"], str(pkg.get("version", "")), node_license(pkg), files=files))
    return comps


def apply_verdicts(comps: list[Component], allowlist: dict[str, dict[str, str]]) -> list[Component]:
    """Set ok/allowlisted. Allowlist keys are '<kind>:<name>'; a matching entry must give a reason."""
    bad = []
    for c in comps:
        ok, chosen = license_verdict(c.license)
        entry = allowlist.get(f"{c.kind}:{c.name}")
        if not ok and entry and entry.get("reason"):
            c.ok, c.allowlisted = True, entry["reason"]
        else:
            c.ok = ok
        if ok and chosen != c.license:
            c.note = (c.note + f" (used under {chosen})").strip()
        if not c.ok:
            bad.append(c)
    return bad


def write_notices(comps: list[Component], out_txt: Path, lic_dir: Path, header: str) -> None:
    """THIRD_PARTY_NOTICES.txt plus licenses/<kind>/<name>/<file> copies."""
    lic_dir.mkdir(parents=True, exist_ok=True)
    lines = [header.rstrip(), ""]
    for kind, title in (("binary", "Bundled programs and libraries"), ("model", "Models"),
                        ("python", "Python packages"), ("node", "Node.js packages (document engine kordoc)"),
                        ("data", "Data")):
        group = sorted((c for c in comps if c.kind == kind), key=lambda c: c.name.lower())
        if not group:
            continue
        lines += [title, "-" * len(title)]
        for c in group:
            safe = re.sub(r"[^A-Za-z0-9._@+-]+", "_", c.name).strip("_")
            target = lic_dir / kind / safe
            copied = []
            for f in c.files:
                if f.is_file():
                    target.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(f, target / f.name)
                    copied.append(f"licenses/{kind}/{safe}/{f.name}")
            line = f"{c.name} {c.version}".strip() + f" -- {c.license or 'UNKNOWN'}"
            if c.note:
                line += f" {c.note}"
            lines.append(line)
            if c.allowlisted:
                lines.append(f"    allowlisted: {c.allowlisted}")
            lines.append("    text: " + (", ".join(copied) if copied else "no license file shipped by the package"))
        lines.append("")
    out_txt.write_text("\r\n".join(lines) + "\r\n", encoding="utf-8")


# ---------------------------------------------------------------------------------------------
# Hashes, split zip, transfer set
# ---------------------------------------------------------------------------------------------

def sha256_file(p: Path, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(chunk), b""):
            h.update(b)
    return h.hexdigest()


def sha256_concat(parts: list[Path], chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    for p in parts:
        with open(p, "rb") as f:
            for b in iter(lambda: f.read(chunk), b""):
                h.update(b)
    return h.hexdigest()


def write_sha256sums(root: Path, files: Iterable[Path], out: Path) -> None:
    lines = []
    for f in sorted(files, key=lambda p: str(p.relative_to(root)).lower()):
        lines.append(f"{sha256_file(f)} *{str(f.relative_to(root)).replace(os.sep, '/')}")
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")


class SplitWriter(io.RawIOBase):
    """Seekable file object that spreads its bytes over <base>.001, <base>.002, ... of part_size bytes,
    so a zip can be written straight into transfer parts without a full-size intermediate."""

    def __init__(self, base: Path, part_size: int) -> None:
        super().__init__()
        if part_size <= 0:
            raise ValueError("part_size must be positive")
        self.base, self.part_size = Path(base), int(part_size)
        self.pos = 0
        self.size = 0
        self._fh: dict[int, Any] = {}

    def part_path(self, i: int) -> Path:
        return self.base.with_name(f"{self.base.name}.{i + 1:03d}")

    def _handle(self, i: int):
        f = self._fh.get(i)
        if f is None:
            p = self.part_path(i)
            f = open(p, "r+b" if p.exists() else "w+b")
            self._fh[i] = f
        return f

    def writable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def readable(self) -> bool:
        return False

    def tell(self) -> int:
        return self.pos

    def seek(self, offset: int, whence: int = 0) -> int:
        if whence == 0:
            self.pos = offset
        elif whence == 1:
            self.pos += offset
        else:
            self.pos = self.size + offset
        return self.pos

    def write(self, b) -> int:
        mv = memoryview(b).cast("B")
        n, done = len(mv), 0
        while done < n:
            i, o = divmod(self.pos, self.part_size)
            f = self._handle(i)
            if f.tell() != o:
                f.seek(o)
            k = min(n - done, self.part_size - o)
            f.write(mv[done:done + k])
            done += k
            self.pos += k
        self.size = max(self.size, self.pos)
        return n

    def flush(self) -> None:
        for f in self._fh.values():
            f.flush()

    def close(self) -> None:
        if not self.closed:
            for f in self._fh.values():
                f.close()
            self._fh.clear()
        super().close()

    def parts(self) -> list[Path]:
        count = max(1, -(-self.size // self.part_size))
        return [self.part_path(i) for i in range(count)]


def write_stored_zip(src_dir: Path, fileobj, arc_root: str) -> int:
    """Store (no compression) every file of src_dir under arc_root/ into fileobj. Returns file count."""
    src_dir = Path(src_dir)
    files = sorted((p for p in src_dir.rglob("*") if p.is_file()), key=lambda p: str(p).lower())
    with zipfile.ZipFile(fileobj, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as z:
        for p in files:
            arc = f"{arc_root}/{p.relative_to(src_dir).as_posix()}"
            zi = zipfile.ZipInfo.from_file(p, arc)
            zi.compress_type = zipfile.ZIP_STORED
            size = p.stat().st_size
            with open(p, "rb") as src, z.open(zi, "w", force_zip64=size >= 0x7FFFFFFF) as dst:
                shutil.copyfileobj(src, dst, 1 << 20)
    return len(files)


def write_split_zip(src_dir: Path, out_dir: Path, zip_name: str, part_bytes: int, arc_root: str) -> tuple[list[Path], str]:
    """Write a stored zip of src_dir as parts <zip_name>.001.. in out_dir. Returns (parts, sha256 of whole zip)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob(f"{zip_name}.*"):
        old.unlink()
    w = SplitWriter(out_dir / zip_name, part_bytes)
    try:
        write_stored_zip(src_dir, w, arc_root)
    finally:
        w.close()
    parts = w.parts()
    return parts, sha256_concat(parts)


def self_test_bat() -> str:
    """자가점검.bat: run `DocAssist.exe self-test` into a 자가점검_결과 folder next to itself and open
    the newest report in Notepad, so the check needs no command window. Same encoding rules as
    join_bat (ASCII logic, UTF-8 echo text, code page 65001); labels instead of ( ) blocks, since a
    folder name with parentheses would end a block early."""
    lines = [
        "@echo off",
        "chcp 65001 >nul",
        "setlocal EnableExtensions DisableDelayedExpansion",
        "title DocAssist 자가점검",
        'cd /d "%~dp0"',
        'set "OUT=%~dp0자가점검_결과"',
        'set "RC=1"',
        'set "MD="',
        'set "EXE=%~dp0DocAssist.exe"',  # full path: NoDefaultCurrentDirectoryInExePath may be set
        'if exist "%EXE%" goto run',
        "echo 이 파일은 DocAssist.exe 와 같은 폴더에 있어야 합니다. 배포본 폴더 안에서 다시 실행하세요.",
        "goto end",
        ":run",
        "echo.",
        "echo 자가점검을 시작합니다. 가상 사례로 기능을 확인하고, 바깥 접속이 막히는지 시험합니다.",
        "echo 몇 분 걸릴 수 있습니다. 이 창을 닫지 마세요.",
        "echo.",
        '"%EXE%" self-test --out "%OUT%"',
        'set "RC=%errorlevel%"',
        "for /f \"delims=\" %%F in ('dir /b /o-d \"%OUT%\\*.md\" 2^>nul') do if not defined MD set \"MD=%%F\"",
        "echo.",
        'if not "%RC%"=="0" goto failed',
        "echo 결과: 통과",
        "goto report",
        ":failed",
        "echo 결과: 확인 필요 · 보고서의 실패 항목을 보고, 자가점검_결과 폴더를 전산 담당자에게 전달하세요.",
        ":report",
        "if not defined MD goto end",
        "echo 보고서: %OUT%\\%MD%",
        "if defined DOCASSIST_NOPAUSE goto end",  # unattended runs (build checks) open no window
        'start "" notepad.exe "%OUT%\\%MD%"',
        ":end",
        "echo.",
        "if not defined DOCASSIST_NOPAUSE pause",
        "exit /b %RC%",
        "",
    ]
    return "\r\n".join(lines)


def join_bat(zip_name: str, folder: str, parts: list[str], zip_sha: str, need_gb: float) -> str:
    """합치기.bat: join parts, check SHA-256 with certutil, extract with Windows tar next to itself.

    Kept ASCII in its logic (UTF-8 only inside echo text) and switched to code page 65001 on its
    first line, so Korean text and Korean folder names with spaces work."""
    plus = "+".join(f'"{p}"' for p in parts)
    checks = "\r\n".join(
        f'if not exist "{p}" (\r\n  echo 조각 파일 {p} 이 이 폴더에 없습니다. 받은 조각을 모두 같은 폴더에 넣고 다시 실행하세요.\r\n  goto fail\r\n)'
        for p in parts)
    lines = [
        "@echo off",
        "chcp 65001 >nul",
        "setlocal EnableExtensions DisableDelayedExpansion",
        "title DocAssist 전송본 합치기",
        'cd /d "%~dp0"',
        f'set "ZIP={zip_name}"',
        f'set "SHA={zip_sha}"',
        'set "TAR=%SystemRoot%\\System32\\tar.exe"',
        'set "CU=%SystemRoot%\\System32\\certutil.exe"',
        "echo.",
        f"echo {folder} 전송본을 합칩니다. 몇 분 걸릴 수 있습니다.",
        "echo.",
        f'if exist "{folder}\\DocAssist.exe" goto already',
        checks,
        f"echo [1/3] 조각 {len(parts)}개를 하나로 합치는 중",
        f"copy /b {plus} \"%ZIP%\" >nul",
        "if errorlevel 1 goto nojoin",
        "echo [2/3] 파일이 온전한지 확인하는 중",
        'set "GOT="',
        "for /f \"skip=1 delims=\" %%H in ('%CU% -hashfile \"%ZIP%\" SHA256') do if not defined GOT set \"GOT=%%H\"",
        'if not defined GOT goto badhash',
        'set "GOT=%GOT: =%"',
        'if /i not "%GOT%"=="%SHA%" goto badhash',
        "echo [3/3] 압축을 푸는 중",
        '"%TAR%" -xf "%ZIP%"',
        "if errorlevel 1 goto noextract",
        f'if not exist "{folder}\\DocAssist.exe" goto noextract',
        'del "%ZIP%" >nul 2>nul',
        "echo.",
        "echo 다 됐습니다.",
        f"echo   1. 이 폴더에 생긴 {folder} 폴더를 쓰실 곳(예: 바탕화면)으로 옮기세요.",
        "echo   2. 그 폴더 안의 DocAssist.exe 를 두 번 누르면 프로그램이 켜집니다.",
        "echo   3. 자세한 안내는 그 폴더 안의 읽어보기.txt 를 보세요.",
        "echo   조각 파일은 이제 지워도 됩니다.",
        "echo.",
        "if not defined DOCASSIST_NOPAUSE pause",
        "exit /b 0",
        "",
        ":already",
        f"echo 이 폴더에 이미 {folder} 폴더가 있습니다.",
        "echo 다시 합치려면 그 폴더를 다른 곳으로 옮기거나 지운 뒤 이 파일을 다시 실행하세요.",
        "goto fail",
        "",
        ":nojoin",
        f"echo 조각을 합치지 못했습니다. 이 폴더가 있는 드라이브에 빈 공간이 {need_gb:.1f} GB 이상 있는지 확인하세요.",
        'del "%ZIP%" >nul 2>nul',
        "goto fail",
        "",
        ":badhash",
        "echo 합친 파일이 원본과 다릅니다. 옮기는 중에 조각이 손상되었을 수 있습니다.",
        "echo SHA256SUMS.txt 로 조각을 하나씩 확인하고, 다른 조각을 다시 받아 넣은 뒤 이 파일을 다시 실행하세요.",
        'del "%ZIP%" >nul 2>nul',
        "goto fail",
        "",
        ":noextract",
        f"echo 압축을 풀지 못했습니다. 빈 공간이 {need_gb:.1f} GB 이상 있는지 확인하고 이 파일을 다시 실행하세요.",
        "goto fail",
        "",
        ":fail",
        "echo.",
        "if not defined DOCASSIST_NOPAUSE pause",
        "exit /b 1",
        "",
    ]
    return "\r\n".join(lines)
