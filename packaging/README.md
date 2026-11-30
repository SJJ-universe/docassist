# Packaging: double-click single-file distribution

```powershell
python tools/build_dist.py --vendor-root <poc>\vendor --gguf <poc>\models\<model>.gguf
python tools/smoke_dist.py --exe dist\DocAssist_0.5.0\DocAssist.exe --cpu
```

`build_dist.py` needs: a python.org Python 3.13 for the build venv (picked automatically when the
current interpreter is conda; `--python` to choose), `node.exe` (`--node`, default from PATH), the
installed kordoc tree `<vendor-root>/kordoc/node_modules`, a llama.cpp build `<vendor-root>/llama/*vulkan*`
(or `--llama cuda`), the PP-OCR models in the kordoc cache (`--kordoc-models`), Pillow in the host
Python (icon) and Microsoft Edge (PDF check). Only the pinned runtime requirements and PyInstaller go
into `build/venv`; PyMuPDF, pytest and playwright never do, and the finished exe is checked for
fitz/pymupdf/mupdf entries.

Output:

```
dist/DocAssist_0.5.0/            DocAssist.exe, models/<gguf> (hardlink), extension/, licenses/,
                                  THIRD_PARTY_NOTICES.txt, 읽어보기.txt, SHA256SUMS.txt
dist/DocAssist_0.5.0_전송본/      DocAssist_0.5.0.zip.001..N (stored zip, split), 합치기.bat,
                                  SHA256SUMS.txt, 전송본_안내.txt
dist/build_report_0.5.0.json      sizes, timings, verification and license results
```

## What is inside DocAssist.exe

| Bundle path | Content |
|---|---|
| `docassist/` | the package plus every non-Python file under it (web, criteria, fieldmaps, guards) |
| `vendor/node/node.exe` | Node.js used by kordoc |
| `vendor/kordoc/node_modules` | kordoc and what it loads, pruned (win32-x64 only, no maps/docs/tests, no MCP server stack, no DirectML) |
| `vendor/kordoc_models/ppocr` | PP-OCRv5 det + Korean rec, exported with `kordoc models --export`; `kordoc_bridge._env()` points `KORDOC_MODEL_CACHE` here |
| `vendor/llama/<build>` | `llama-server.exe`, its DLLs (PE import walk), all ggml backends except RPC, VC++ runtime |
| `samples/out/*.zip` | fictional practice bundles («예시 서류로 써 보기», «가상 사례 불러오기») |
| `docassist_bundle.json` | marker that identifies a DocAssist extraction folder |

The pruned kordoc copy is accepted only when it gives the same parse results as the original tree
for HWPX, text PDF, a scanned PDF page (OCR), a PNG image (OCR), DOCX and XLSX, and when generate,
render (PDF through Edge, PNG), compare and `models --status` work (`packaging/kordoc_verify.py`). The
pruned llama build must load the model and answer on the GPU and with `-ngl 0 --device none`.

## Onefile extraction

PyInstaller extracts the bundle on every start into `%LOCALAPPDATA%\DocAssist\runtime\_MEI*`
(`runtime_tmpdir`; the Windows bootloader expands environment variables and creates the folders, verified
with PyInstaller 6.21.0). The bootloader removes the folder after a normal exit. A running instance holds
`.docassist_run.lock` open inside its folder; at start-up the launcher removes sibling `_MEI*` folders whose
lock can be deleted and which can be renamed (both fail while a process uses the folder), i.e. folders
left by a killed instance. Outside the dedicated runtime folder only folders with the DocAssist marker
are considered.

## Licenses

`build_dist.py` collects package.json licenses of the staged node_modules, Python distribution metadata
of the build venv (minus build-only tools), Python, the PyInstaller bootloader, Node.js, llama.cpp,
LLVM OpenMP, the VC++ runtime, PP-OCRv5 and the GGUF model, writes `THIRD_PARTY_NOTICES.txt` and
`licenses/`, and fails on GPL/AGPL/LGPL/SSPL/BSL or unknown licenses unless
`packaging/license_allowlist.json` names the component with a reason. License texts that the
upstream folders do not ship are kept in `packaging/licenses/`.

Screen font: the screens use Pretendard Variable (v1.3.9, SIL Open Font License 1.1), bundled as
`docassist/web/fonts/PretendardVariable.woff2` with its licence `docassist/web/fonts/OFL.txt`; both ship
inside the exe as non-Python files of the package (row `docassist/` above), so nothing is fetched at run
time. `license_scan` in `tools/build_dist.py` names it as the component `data:Pretendard` (OFL-1.1 is outside
the permissive set, so the allowlist entry of that name carries the reason), which puts it in
THIRD_PARTY_NOTICES and copies `packaging/licenses/Pretendard-OFL-1.1.txt` into the dist `licenses/` folder;
the bundle check requires the font and its licence inside the exe.
