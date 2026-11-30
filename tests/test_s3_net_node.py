"""S3-net: node preload guard (docassist/guards/offline-guard.cjs) and its use in kordoc_bridge.run_cli.

Deliberate attempts run only in a node process whose guard is verified loaded first; every one must be
refused inside node (error code EDOCASSIST_OFFLINE) before a socket or DNS query is made.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from docassist import kordoc_bridge, netguard, opinion

GUARD = kordoc_bridge.guard_path()

PRELUDE = r"""
const g = globalThis[Symbol.for('docassist.netguard')];
if (!g || g.isLocal('1.1.1.1') || g.isLocal('example.com')) { console.log(JSON.stringify({guard: false})); process.exit(3); }
const wait = (p) => Promise.race([p, new Promise((r) => setTimeout(() => r({timeout: true}), 8000).unref())]);
const code = (e) => (e && ((e.cause && e.cause.code) || e.code)) || String(e);
const ev = (emitter, okEvent) => wait(new Promise((r) => {
  emitter.on(okEvent, () => r({ok: true})); emitter.on('error', (e) => r({error: code(e)}));
}));
const cb = (fn) => wait(new Promise((r) => fn((e) => r(e ? {error: code(e)} : {ok: true}))));
const pr = (p) => wait(p.then(() => ({ok: true}), (e) => ({error: code(e)})));
"""


def _node() -> str:
    try:
        return kordoc_bridge._node()  # noqa: SLF001
    except kordoc_bridge.KordocUnavailable:
        pytest.skip("node not installed")


def run_node(script: str, *flags: str, prelude: bool = True, timeout: int = 60) -> tuple[dict, list[dict], str]:
    cmd = kordoc_bridge.node_command([*flags, "-e", (PRELUDE if prelude else "") + script])
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
                          env=kordoc_bridge._env())  # noqa: SLF001
    clean, events = kordoc_bridge.split_guard_lines(proc.stderr)
    out = proc.stdout.strip().splitlines()
    assert out, f"node printed nothing; stderr: {clean[-800:]}"
    return json.loads(out[-1]), events, clean


@pytest.fixture(autouse=True)
def _need_node():
    assert GUARD.is_file()
    _node()


@pytest.fixture()
def loopback_server():
    class H(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            body = b"local-ok"
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_address[1]
    srv.shutdown()
    srv.server_close()


def test_run_cli_always_loads_the_guard():
    cmd = kordoc_bridge.node_command(["x.js"])
    assert cmd[1:3] == ["--require", str(GUARD)] and cmd[-1] == "x.js"
    proc = kordoc_bridge.run_cli(["--version"], timeout=60)
    assert proc.returncode == 0 and proc.stdout.strip()
    assert kordoc_bridge.GUARD_LINE not in proc.stderr


def test_every_network_api_is_refused():
    out, events, clean = run_node(r"""
const net = require('net'), tls = require('tls'), dns = require('dns'), http = require('http'),
      https = require('https'), http2 = require('http2'), dgram = require('dgram');
(async () => {
  const o = {guard: true};
  o.fetch = await pr(fetch('https://example.com/'));
  o.fetch_url = await pr(fetch(new URL('http://1.1.1.1/')));
  o.net_connect = await ev(net.connect(443, '1.1.1.1'), 'connect');
  o.net_create = await ev(net.createConnection({host: 'example.com', port: 80}), 'connect');
  o.socket_connect = await ev(new net.Socket().connect({host: '1.1.1.1', port: 443}), 'connect');
  o.tls_connect = await ev(tls.connect({host: 'example.com', port: 443, servername: 'example.com'}), 'secureConnect');
  o.http_get = await ev(http.get('http://example.com/'), 'response');
  o.http_request_opts = await ev(http.request({hostname: '1.1.1.1', port: 80, path: '/'}).end(), 'response');
  o.https_get = await ev(https.get('https://example.com/', {headers: {}}), 'response');
  o.h2 = await ev(http2.connect('https://example.com'), 'connect');
  o.dns_lookup = await cb((done) => dns.lookup('example.com', done));
  o.dns_resolve4 = await cb((done) => dns.resolve4('example.com', done));
  o.dns_resolver = await cb((done) => new dns.Resolver().resolveTxt('example.com', done));
  o.dns_reverse = await cb((done) => dns.reverse('1.1.1.1', done));
  o.dns_promises = await pr(dns.promises.lookup('example.com'));
  o.dns_promises_resolve = await pr(require('dns/promises').resolve('example.com'));
  const u = dgram.createSocket('udp4');
  o.udp_send = await cb((done) => u.send(Buffer.from('x'), 53, '1.1.1.1', done));
  u.close();
  const srv = net.createServer();
  o.listen_lan = await wait(new Promise((r) => { srv.on('error', (e) => r({error: code(e)}));
                                                 srv.on('listening', () => { srv.close(); r({ok: true}); });
                                                 srv.listen(0, '0.0.0.0'); }));
  if (typeof WebSocket === 'function') {
    try { new WebSocket('wss://example.com/'); o.websocket = {ok: true}; } catch (e) { o.websocket = {error: code(e)}; }
  }
  console.log(JSON.stringify(o));
})();
""")
    assert out.get("guard") is True, out
    names = [k for k in out if k != "guard"]
    assert len(names) >= 18
    for k in names:
        assert out[k].get("error") == "EDOCASSIST_OFFLINE", (k, out[k])
    kinds = {e["kind"] for e in events}
    for k in ("fetch", "net.connect", "tls.connect", "http.request", "https.request", "http2.connect", "dns.lookup",
              "dns.resolve", "dns.reverse", "udp.send", "listen"):
        assert k in kinds, (k, kinds)
    assert kordoc_bridge.GUARD_LINE not in clean


def test_esm_named_imports_see_the_patch():
    out, events, _ = run_node(r"""
import { connect } from 'node:net';
import { lookup } from 'node:dns';
const g = globalThis[Symbol.for('docassist.netguard')];
const code = (e) => (e && e.code) || String(e);
const a = await new Promise((r) => { const s = connect(443, '1.1.1.1'); s.on('error', (e) => r(code(e))); s.on('connect', () => r('connected')); });
const b = await new Promise((r) => lookup('example.com', (e) => r(e ? code(e) : 'resolved')));
console.log(JSON.stringify({guard: Boolean(g), a, b}));
""", "--input-type=module", prelude=False)
    assert out == {"guard": True, "a": "EDOCASSIST_OFFLINE", "b": "EDOCASSIST_OFFLINE"}


def test_loopback_still_works(loopback_server):
    port = loopback_server
    out, events, _ = run_node(f"""
const http = require('http');
(async () => {{
  const a = await fetch('http://127.0.0.1:{port}/').then((r) => r.text(), (e) => 'ERR ' + code(e));
  const b = await new Promise((r) => http.get('http://localhost:{port}/', (res) => {{
    let t = ''; res.on('data', (d) => (t += d)); res.on('end', () => r(t)); }}).on('error', (e) => r('ERR ' + code(e))));
  console.log(JSON.stringify({{a, b}}));
}})();
""")
    assert out == {"a": "local-ok", "b": "local-ok"}
    assert not [e for e in events if e["kind"] != "child"]


def test_forked_and_spawned_node_children_keep_the_guard(tmp_path):
    child = tmp_path / "child.js"
    child.write_text("""
const g = globalThis[Symbol.for('docassist.netguard')];
const s = require('net').connect(443, '1.1.1.1');
s.on('error', (e) => { console.log(JSON.stringify({guard: Boolean(g), code: e.code})); process.exit(0); });
s.on('connect', () => { console.log(JSON.stringify({guard: Boolean(g), code: 'connected'})); process.exit(0); });
""", encoding="utf-8")
    parent = tmp_path / "parent.js"  # a file, not -e: process.execArgv of `node -e` carries the script
    parent.write_text(f"""
const cp = require('child_process');
const forked = cp.fork({json.dumps(str(child))}, [], {{silent: true}});
let a = '';
forked.stdout.on('data', (d) => (a += d));
forked.on('exit', () => {{
  const b = cp.spawnSync(process.execPath, [{json.dumps(str(child))}], {{encoding: 'utf-8'}});
  console.log(JSON.stringify({{fork: JSON.parse(a), spawn: JSON.parse(b.stdout), spawnErr: b.stderr}}));
}});
""", encoding="utf-8")
    proc = subprocess.run(kordoc_bridge.node_command([str(parent)]), capture_output=True, text=True,
                          encoding="utf-8", timeout=60, env=kordoc_bridge._env())  # noqa: SLF001
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    assert out["fork"] == {"guard": True, "code": "EDOCASSIST_OFFLINE"}
    assert out["spawn"] == {"guard": True, "code": "EDOCASSIST_OFFLINE"}  # via NODE_OPTIONS
    assert kordoc_bridge.GUARD_LINE in out["spawnErr"]


def test_chromium_children_get_network_flags(tmp_path):
    out, _, _ = run_node(r"""
console.log(JSON.stringify({edge: g.isChromium('C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe'),
  chrome: g.isChromium('/usr/bin/google-chrome'), node: g.isChromium(process.execPath),
  args: g.chromiumArgs(['--headless', '--proxy-server=http://10.0.0.1:8080', '--disable-features=Translate,MediaRouter'])}));
""")
    assert out["edge"] and out["chrome"] and not out["node"]
    args = out["args"]
    feats = [a for a in args if a.startswith("--disable-features=")]
    assert len(feats) == 1  # Chromium reads only the last one: puppeteer's list is merged with ours
    names = feats[0].split("=", 1)[1].split(",")
    assert {"Translate", "MediaRouter", "msImplicitSignin", "msOneAuthWAM", "msLoadOneAuthInBackground"} <= set(names)
    assert "--proxy-server=http://127.0.0.1:9" in args and "--proxy-server=http://10.0.0.1:8080" not in args
    assert any(a.startswith("--host-resolver-rules=MAP * ~NOTFOUND") for a in args)
    for flag in ("--disable-background-networking", "--disable-component-update", "--no-pings",
                 "--disable-domain-reliability", "--disable-sync", "--no-first-run"):
        assert flag in args

    # a stand-in executable named msedge.exe (a copy of cmd.exe) echoes the arguments it really got
    cmd_exe = shutil.which("cmd.exe")
    if not cmd_exe:
        pytest.skip("cmd.exe not found")
    fake = tmp_path / "msedge.exe"
    shutil.copyfile(cmd_exe, fake)
    out, events, _ = run_node(f"""
const r = require('child_process').spawnSync({json.dumps(str(fake))}, ['/d', '/c', 'echo', 'ARGS'], {{encoding: 'utf-8'}});
console.log(JSON.stringify({{line: r.stdout.trim()}}));
""")
    assert out["line"].startswith("ARGS") and "--host-resolver-rules=" in out["line"]
    assert "--proxy-server=http://127.0.0.1:9" in out["line"]
    assert any(e["kind"] == "child" and e["program"] == "msedge.exe" and e["flags"] for e in events)


def test_split_guard_lines_removes_and_parses():
    err = ('warn 1\n[docassist-netguard] {"kind":"fetch","target":"example.com"}\n'
           'partial[docassist-netguard] {"kind":"child","program":"msedge.exe","flags":true}\nwarn 2\n')
    clean, events = kordoc_bridge.split_guard_lines(err)
    assert clean == "warn 1\npartial\nwarn 2\n"
    assert events == [{"kind": "fetch", "target": "example.com"},
                      {"kind": "child", "program": "msedge.exe", "flags": True}]


def test_probe_node_guard_all_blocked(home):
    before = netguard.status()["blocked_total"]
    rows = kordoc_bridge.probe_node_guard()
    assert [r["name"] for r in rows] == ["node_fetch", "node_connect", "node_dns", "node_https"]
    for r in rows:
        assert r["result"] == "blocked" and r["ok"], r
    st = netguard.status()
    assert st["blocked_total"] >= before + 4
    assert {"node.fetch", "node.net.connect", "node.dns.lookup", "node.https.request"} <= set(st["by_kind"])


def test_kordoc_render_with_edge_under_the_guard(home, tmp_path):
    edge = Path(opinion.EDGE)
    puppeteer = Path(kordoc_bridge._cli()).parents[2] / "puppeteer-core"  # noqa: SLF001
    if not edge.is_file() or not puppeteer.is_dir():
        pytest.skip("Edge or puppeteer-core not installed")
    hwpx = kordoc_bridge.generate_hwpx("# 시험\n\n- 가상 사례 문장입니다.\n", tmp_path / "t.hwpx")
    parsed = kordoc_bridge.parse(hwpx)
    assert parsed.ok and "가상 사례" in parsed.markdown
    pdf = kordoc_bridge.render(hwpx, tmp_path / "t.pdf", fmt="pdf", browser=str(edge))
    assert pdf.read_bytes()[:5] == b"%PDF-"
    kids = {c["program"].lower(): c for c in netguard.status()["children"] if c["source"] == "node"}
    assert kids["msedge.exe"].get("network_flags") is True
