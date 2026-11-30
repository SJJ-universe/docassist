# Offline test («외부 통신 0건»)

The program promises zero external traffic: every paper stays on this PC. This document describes how
that promise is enforced and checked, what each check proves and what it does not, and how to rerun
everything. Generated records are Korean because 전산 담당자 and the users read them; this document is
English like the rest of `docs/`.

## Layers

| # | Layer | Where | Kind |
|---|---|---|---|
| 1 | In-process guard (Python audit hook) | `docassist/netguard.py` | enforcement + record |
| 2 | Node preload guard for kordoc | `docassist/guards/offline-guard.cjs`, `kordoc_bridge.run_cli` | enforcement + record |
| 3 | Browser flags for the Edge that kordoc starts | same guard (child_process patch) | enforcement |
| 4 | Process-tree monitor (observed run) | `tools/offline_check.py` | observation |
| 5 | Distribution string scan | `tools/scan_strings.py` | static review |
| 6 | Windows Sandbox without a network adapter | `tools/sandbox_offline.py`, `tools/sandbox_offline.wsb` | true no-network run |
| - | Self-test (자가점검) that bundles the workflow and the deliberate attempts | `docassist/selftest.py` | packaged check |

### 1. In-process guard (`netguard.install()`)

Installed at the top of `__main__.main()` and in `create_app()`; idempotent; cannot be removed.
CPython calls the audit hook *before* the operating-system call, so a refused operation never builds
a packet.

- Refused: `socket.connect`/`connect_ex`, `sendto`, `sendmsg` to a non-loopback address (a host name
  in the address is refused too, because the C layer would resolve it); name resolution of non-local
  names (`getaddrinfo`, `gethostbyname(_ex)`, `gethostbyaddr`, `getnameinfo`); `socket.bind` to
  anything but loopback (also `""`/`0.0.0.0`: the server never listens on the LAN);
  `webbrowser.open`/`os.startfile` of a non-loopback http(s) URL.
- Allowed: 127.0.0.0/8, ::1, ::ffff:127.x, `localhost`, empty host for lookups, non-INET families,
  numeric IP lookups (no DNS query; the connect is checked).
- asyncio on Windows connects with `ConnectEx`/`WSASendTo` below the audit layer, so
  `IocpProactor.connect`/`sendto` get the same check.
- At install the environment is scrubbed for children: proxy variables removed (a proxy on this PC
  would otherwise relay "loopback" traffic outward), model-download `LLAMA_ARG_*` variables removed,
  `LLAMA_ARG_OFFLINE=1` set (llama-server's own `--offline`, "prevents network access").
- Child programs (`subprocess.Popen`, `os.system/spawn/exec`) are logged with the program name and
  arguments shortened to file names; inline scripts become `(script)`; the environment is never logged.
- Records: counters, ring buffer of the last 100 blocked attempts (time, kind, target, caller
  module:function), JSONL in `<home>/logs/netguard.log`, `net.blocked` rows in the audit table. The hook
  only appends to memory; a flusher thread (and every `status()` call) writes the file and SQLite, so
  the hook never re-enters SQLite.
- API: `GET /api/netguard` (status + chip text), `POST /api/netguard/probe` (deliberate attempts inside
  the app process; refuses to run if the guard is not installed). The top-bar chip reads
  «오프라인 · 외부 전송 0건» and appends «· 외부 접속 시도 n건 차단» with the latest attempts in its
  tooltip; «자세히» lists the last ten.

Proves: no Python code in the app process (ours or a library's) can open a non-loopback socket, send a
datagram, resolve a public name or listen on the LAN, and every attempt is recorded.
Does not prove: anything about native code that bypasses CPython's socket module (ctypes/WinHTTP in a
DLL) — none is used, and layers 4 and 6 cover it; anything about other processes.

### 2. Node preload guard

`kordoc_bridge.run_cli` runs `node --require docassist/guards/offline-guard.cjs <kordoc cli.js> ...`
(path from `APP_ROOT`, so the frozen app finds it under `_MEIPASS`), still with `KORDOC_OFFLINE=1`.
The guard patches `net.connect/createConnection/Socket.prototype.connect`, `tls.connect`,
`http(s).request/get`, `http2.connect`, `dgram` send/connect, `net.Server.listen` (non-loopback),
`dns.lookup/lookupService/resolve*/reverse` (callback, `Resolver` and promises APIs), `globalThis.fetch`
and `WebSocket`, then calls `module.syncBuiltinESMExports()` so kordoc's ESM named imports see the
patched functions (tested). A refusal fails like a network error with code `EDOCASSIST_OFFLINE` and
prints `[docassist-netguard] {"kind":...,"target":...}` on stderr; `run_cli` strips those lines from
the stderr it returns and records them in layer 1. Forked node children keep the guard
(`execArgv`), other node children get it through `NODE_OPTIONS`; proxy variables are removed.

Verified with the guard on: parse HWPX, text PDF, the scanned PDF with `--ocr-lines` (1 OCR block),
generate (MD -> HWPX), render (HWPX -> PDF through Edge; puppeteer's DevTools connection on 127.0.0.1
works), compare. The whole suite runs with it.

### 3. Edge flags

When kordoc's puppeteer spawns a Chromium-family browser the guard appends
`--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE localhost , EXCLUDE 127.0.0.1`,
`--proxy-server=http://127.0.0.1:9`, `--proxy-bypass-list=localhost;127.0.0.1;[::1]` (loopback stays
direct; `<-loopback>` would push loopback into the dead proxy), `--disable-background-networking`,
`--disable-component-update`, `--no-pings`, `--disable-domain-reliability`, `--disable-sync`,
`--no-first-run`, `--dns-prefetch-disable`, and merges into the single `--disable-features` list
(Chromium reads only the last one):
`msImplicitSignin, msOneAuthWAM, msLoadOneAuthInBackground, msEnableProfileAADAccountSSO,
msM365LinksImplicitSignin, msImplicitSignInNetworkRetry`.

Why the feature list: the first observed run caught headless Edge 155 opening TLS connections to
Microsoft 365 addresses (`40.104.69.50:443`, `52.110.15.87:443`) even with the resolver and proxy
flags. A fresh profile is signed in with the Windows account through OneAuth/WAM, which does not use
Chromium's network service. Experiments with plain headless Edge: base flags -> 2 external
connections; `--inprivate` -> still 2; only `msImplicitSignin` -> still 2; the full list above -> none.
kordoc's render page also aborts every non-`data:`/`about:` request by itself.

Proves (with layer 4): the PDF output path stays on loopback on this Edge build.
Does not prove: future Edge builds may add services; rerun layer 4 after an Edge update.

### 4. Observed run (`tools/offline_check.py`)

Starts the app (dev, or `--exe DocAssist.exe`) with a temporary home and token, drives the full
workflow over HTTP (the self-test steps against a real HTTP client), runs `POST /api/netguard/probe`,
and meanwhile polls `psutil.net_connections()` every 150 ms, keeping every endpoint of the app's whole
process tree (python, llama-server, node, Edge and its children, orphans included). Loopback is fine;
any other remote address, a socket listening on a non-loopback address, an Edge without the flags or
llama-server with download flags is a failure. Stops the app with CTRL_BREAK (uvicorn shuts down, the
model server stops) and only then ends leftover processes of its own tree by PID and creation time.
Writes `외부통신_시험기록_<date>.md/.json`.

Does not prove: DNS queries are sent by the Windows DNS Client service (svchost), not by the process,
so they never appear in a per-process table (layers 1-2 refuse lookups before they happen); a
connection shorter than the poll interval can slip between two polls (layers 1-2 refuse it before it
exists; layer 6 has no network at all); a different process relaying for us (a local proxy) is not in
our tree.

### 5. String scan (`tools/scan_strings.py`)

Reads every file of a folder or a PyInstaller one-file exe (CArchive entries and every module of the
embedded PYZ through `PyInstaller.archive.readers`; zip-based files member by member), extracts ASCII
and UTF-16LE strings and finds URLs, host names and IPv4 literals. Classes: loopback, XML namespace,
docs/licence (plus strings found only in READMEs, source maps, type declarations, tests, package.json,
fonts or files for another OS, signing-certificate URLs, example domains, documentation-shaped paths),
network code path (each with a Korean reason why it never runs), and «확인 필요» (a link in code with an
unknown host: for a person to read, not a failure). Method idea from Docufinder Lite; no code reused.

Proves: every network-capable code path in the shipped files is known and explained.
Does not prove: run-time behaviour (computed URLs); that is what layers 1-4 and 6 are for.

### 6. Windows Sandbox (`tools/sandbox_offline.py`)

Generates the configuration from `tools/sandbox_offline.wsb` (`<Networking>Disable</Networking>`,
8 GB, vGPU/clipboard/printer off, distribution and control scripts read-only, output writable; the
tool refuses a config that enables networking or maps the distribution writable). `wsb start` boots the
sandbox headless; a System `wsb exec` probes the folder mapping (falls back to `wsb share`);
`wsb connect` opens the user session so the LogonCommand runs `run.cmd` as the sandbox user, with
exec fallbacks. `run.cmd` writes `network_check.txt` (adapters, non-loopback addresses, default routes;
only when none exist it tries `Test-NetConnection 1.1.1.1 -Port 443` and `Resolve-DnsName example.com`,
which must fail) and runs the payload only when `NETWORK_DOWN=1`. The host waits for `done.txt`, stops
the sandbox it started by id and writes `샌드박스_오프라인_시험_<date>.md/.json`.

Proves: the distribution completes its self-test on a machine with no network path at all, which
covers everything layers 1-5 cannot see (DNS service, native code, Edge internals, other processes).
Does not prove: behaviour with a network present (that is layers 1-4). The sandbox has no GPU, so the
model runs on the CPU there.

### Self-test (`docassist/selftest.py`, `DocAssist.exe self-test [--out DIR]`)

In-process and headless (in-process HTTP client, no listening socket), on a temporary data folder that
is deleted afterwards; the reviewer's data folder and inbox are never opened. Steps: environment ->
model (started when installed) -> ingest 0731 and 0802 -> judge -> evidence search -> opinion draft,
edit, confirm, export HWPX + PDF -> supplement re-review -> autofill API on the fictional mock form
(field map + match + input log) -> pairing code -> guard state -> 10 deliberate attempts (6 Python:
TCP 1.1.1.1:443, DNS example.com, httpx https://example.com, asyncio 1.1.1.1:443, UDP 1.1.1.1:53,
bind 0.0.0.0; 4 node: fetch, net.connect, dns.lookup, https.get) -> audit/log records. Expected
outcomes with the model: 0731 = 충족 11 · 불일치 1 · 보완 필요 1 · 판단 유보 1, 0802 = 충족 14,
0731 after the supplement = 충족 13 · 판단 유보 1 (`selftest.EXPECTED_MODEL`). Without a model the model
items stay 판단 유보 (`selftest.EXPECTED_NO_MODEL`; C-05 does not apply to 0802); `--require-model`
makes a missing model a failure. Exit code 0 only when every step and expectation passed.

Every deliberate attempt (here, in `/api/netguard/probe`, in the node probe and in the tests) is run
only after checking that the guard is installed and that its decision for that target is "block".

## How to rerun

```powershell
# development; kordoc and the model by absolute path (they are git-ignored)
$env:DOCASSIST_KORDOC = "...\vendor\kordoc\node_modules\kordoc\dist\cli.js"
$env:DOCASSIST_LLAMA_BIN = "...\<llama.cpp build>\llama-server.exe"
$env:DOCASSIST_LLAMA_GGUF = "...\<model>.gguf"
$env:DOCASSIST_LLM_URL = "http://127.0.0.1:8182/v1"

python -m docassist.selftest --require-model --out .\out\selftest                       # self-test
python tools\offline_check.py --port 8811 --out .\out                                   # observed run (dev)
python tools\offline_check.py --exe dist\DocAssist_0.5.0\DocAssist.exe --out .\out      # observed run (built exe)
python tools\scan_strings.py dist\DocAssist_0.5.0\DocAssist.exe --out .\out             # string scan (exe or folder)
python tools\sandbox_offline.py --dist dist\DocAssist_0.5.0 --out C:\temp\wsb_out       # sandbox, real dist
python tools\sandbox_offline.py --standin --out C:\temp\wsb_out                         # sandbox harness only
python -m pytest tests -k s3_net                                                        # the network tests
```

The sandbox opens a window on the desktop for the length of the run and is stopped by id at the end.
Keep the output path ASCII when possible.

## Results

The records of a build (self-test report, observed run, string scan) are written with the commands above into
`docs/report/records/`. A build without these records has not been checked. No record of the Windows Sandbox
run (layer 6) is kept for 0.5.0: the method and the tool are described above and can be run on any build.

## Open risks

- Edge builds change; a new Edge service could open connections the flags do not cover. Rerun the
  observed run after Edge updates; the sandbox run is unaffected. A bundled Chromium headless shell
  would remove the dependency on the installed Edge (product decision).
- The audit hook covers CPython sockets only. Native code making its own sockets (none known in the
  app) is visible only to layers 4 and 6.
- A local proxy or another process relaying traffic is outside the app's process tree; proxy variables
  are removed and Edge is pinned to a dead proxy, but layer 4 cannot see such a relay.
- The process-tree monitor polls; very short connections can be missed between polls.
