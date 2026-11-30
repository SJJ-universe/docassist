/* DocAssist offline guard for the document engine (kordoc, MIT) and any node process it starts.
 *
 * Loaded with `node --require <this file> <kordoc cli.js> ...` (docassist/kordoc_bridge.run_cli).
 * It patches the node built-ins in place, before kordoc runs, so every network path refuses a
 * target that is not this PC (127.0.0.0/8, ::1, localhost):
 *   net.connect / createConnection / Socket.prototype.connect, tls.connect, http(s).request/get,
 *   http2.connect, dgram send/connect, net.Server listen on a non-loopback address,
 *   dns.lookup / lookupService / resolve* / reverse (callback, Resolver and promises APIs),
 *   globalThis.fetch and globalThis.WebSocket.
 * module.syncBuiltinESMExports() then makes ESM named imports (import { connect } from "net")
 * see the patched functions too.
 *
 * Child programs: a Chromium-family browser (Edge/Chrome, launched by puppeteer for `kordoc render`)
 * gets flags that keep it off the network except loopback; node children (fork) keep this guard.
 *
 * A refused attempt fails like an ordinary network error (code EDOCASSIST_OFFLINE) and prints one
 * stderr line `[docassist-netguard] {"kind":...,"target":...}`; run_cli removes those lines from the
 * stderr it returns and records them. Child programs are reported the same way with kind "child".
 */
"use strict";

(function installGuard() {
  const KEY = Symbol.for("docassist.netguard");
  if (globalThis[KEY]) return;

  const fs = require("fs");
  const path = require("path");
  const net = require("net");
  const tls = require("tls");
  const dns = require("dns");
  const http = require("http");
  const https = require("https");
  const cp = require("child_process");
  const Module = require("module");

  const PREFIX = "[docassist-netguard] ";
  const CODE = "EDOCASSIST_OFFLINE";
  const GUARD_PATH = __filename;
  const blocked = [];

  // ---- decisions ------------------------------------------------------------------------
  function clean(host) {
    let h = String(host == null ? "" : host).trim().toLowerCase();
    if (h.startsWith("[") && h.includes("]")) h = h.slice(1, h.indexOf("]"));
    if (h.endsWith(".")) h = h.slice(0, -1);
    const zone = h.indexOf("%");
    if (zone >= 0) h = h.slice(0, zone);
    return h;
  }

  function isLoopbackIp(h) {
    if (net.isIPv4(h)) return h.split(".")[0] === "127";
    if (net.isIPv6(h)) {
      if (h === "::1" || /^0{0,4}(:0{0,4}){6}:0{0,3}1$/.test(h)) return true;
      const m = h.match(/^::ffff:(\d+\.\d+\.\d+\.\d+)$/);
      return Boolean(m && m[1].split(".")[0] === "127");
    }
    return false;
  }

  /** Destination check. An omitted host means localhost in node's network APIs. */
  function isLocal(host) {
    const h = clean(host);
    if (!h || h === "localhost") return true;
    if (h === "0.0.0.0" || h === "::") return true; // unspecified: never leaves this PC
    return isLoopbackIp(h);
  }

  /** Listening address check: omitted or unspecified means every interface (LAN). */
  function isLocalListen(host) {
    const h = clean(host);
    if (h === "localhost") return true;
    return Boolean(h) && isLoopbackIp(h);
  }

  function fmt(host, port) {
    const h = clean(host) || "localhost";
    if (port === undefined || port === null || port === "") return h;
    return h.includes(":") ? `[${h}]:${port}` : `${h}:${port}`;
  }

  // ---- reporting ------------------------------------------------------------------------
  function emit(obj) {
    const line = PREFIX + JSON.stringify(obj) + "\n";
    try {
      fs.writeSync(2, line);
    } catch (_) {
      try {
        process.stderr.write(line);
      } catch (__) {
        /* nothing else to do */
      }
    }
  }

  function makeError(kind, target) {
    const err = new Error(
      `docassist offline guard refused ${kind} to ${target} (this program works on this PC only)`
    );
    err.code = CODE;
    err.syscall = kind;
    err.hostname = target;
    err.docassistBlocked = true;
    return err;
  }

  function refuse(kind, target) {
    const rec = { kind, target: String(target).slice(0, 200), pid: process.pid, ts: Date.now() };
    blocked.push(rec);
    emit(rec);
    return makeError(kind, rec.target);
  }

  /** A socket that never connects: callers (ClientRequest, http2 sessions) wait for "connect",
   * then get the refusal as an ordinary socket error. */
  function failingSocket(err) {
    const s = new net.Socket();
    s.connecting = true;
    process.nextTick(() => s.destroy(err));
    return s;
  }

  // ---- net / tls ------------------------------------------------------------------------
  let outerKind = null; // set while a higher-level wrapper (tls.connect, net.connect) is on the stack

  function connectTarget(args) {
    let a0 = args[0];
    if (Array.isArray(a0)) a0 = a0[0]; // node's internal normalized-args form
    if (a0 && typeof a0 === "object") {
      if (a0.path) return null; // named pipe / unix socket: local IPC
      return { host: a0.host || a0.hostname, port: a0.port };
    }
    if (typeof a0 === "string" && a0 !== "" && Number.isNaN(Number(a0))) return null; // pipe path
    return { host: typeof args[1] === "string" ? args[1] : undefined, port: a0 };
  }

  const origSocketConnect = net.Socket.prototype.connect;
  net.Socket.prototype.connect = function connect(...args) {
    const t = connectTarget(args);
    if (t && !isLocal(t.host)) {
      const err = refuse(outerKind || "net.connect", fmt(t.host, t.port));
      process.nextTick(() => this.destroy(err));
      return this;
    }
    return origSocketConnect.apply(this, args);
  };

  function wrapOuter(obj, name, kind) {
    const orig = obj[name];
    if (typeof orig !== "function") return;
    obj[name] = function (...args) {
      const prev = outerKind;
      outerKind = outerKind || kind;
      try {
        return orig.apply(this, args);
      } finally {
        outerKind = prev;
      }
    };
  }
  wrapOuter(net, "connect", "net.connect");
  wrapOuter(net, "createConnection", "net.connect");
  wrapOuter(tls, "connect", "tls.connect");

  const origListen = net.Server.prototype.listen;
  net.Server.prototype.listen = function listen(...args) {
    let host;
    let tcp = true;
    const a0 = args[0];
    if (a0 && typeof a0 === "object" && !Array.isArray(a0)) {
      if (a0.path || a0.handle || a0._handle || a0.fd !== undefined) tcp = false;
      host = a0.host;
    } else if (typeof a0 === "string" && Number.isNaN(Number(a0))) {
      tcp = false; // pipe path
    } else {
      host = typeof args[1] === "string" ? args[1] : undefined;
    }
    if (tcp && !isLocalListen(host)) {
      const err = refuse("listen", fmt(host || "0.0.0.0", typeof a0 === "object" && a0 ? a0.port : a0));
      process.nextTick(() => this.emit("error", err));
      return this;
    }
    return origListen.apply(this, args);
  };

  // ---- http / https / http2 -------------------------------------------------------------
  function requestTarget(args, defaultPort) {
    let url = null;
    let opts = null;
    if (typeof args[0] === "string" || args[0] instanceof URL) {
      try {
        url = new URL(String(args[0]));
      } catch (_) {
        url = null;
      }
      if (args[1] && typeof args[1] === "object") opts = args[1];
    } else if (args[0] && typeof args[0] === "object") {
      opts = args[0];
    }
    if (opts && opts.socketPath) return null;
    let host = (opts && (opts.hostname || opts.host)) || (url && url.hostname) || "localhost";
    if (opts && !opts.hostname && typeof opts.host === "string" && /^[^:\[\]]+:\d+$/.test(opts.host)) {
      host = opts.host.split(":")[0];
    }
    const port = (opts && opts.port) || (url && url.port) || defaultPort;
    return { host, port };
  }

  function wrapRequest(mod, name, kind, defaultPort) {
    const orig = mod[name];
    if (typeof orig !== "function") return;
    mod[name] = function (...args) {
      const t = requestTarget(args, defaultPort);
      if (t && !isLocal(t.host)) {
        const err = refuse(kind, fmt(t.host, t.port));
        // agent null + createConnection: ClientRequest uses our failing socket (agent false would
        // build a fresh Agent and connect through it)
        const fail = { agent: null, createConnection: () => failingSocket(err) };
        let next;
        if (typeof args[0] === "string" || args[0] instanceof URL) {
          if (args[1] && typeof args[1] === "object") next = [args[0], { ...args[1], ...fail }, ...args.slice(2)];
          else next = [args[0], fail, ...args.slice(1)];
        } else {
          next = [{ ...(args[0] || {}), ...fail }, ...args.slice(1)];
        }
        return orig.apply(this, next);
      }
      return orig.apply(this, args);
    };
  }
  wrapRequest(http, "request", "http.request", 80);
  wrapRequest(http, "get", "http.request", 80);
  wrapRequest(https, "request", "https.request", 443);
  wrapRequest(https, "get", "https.request", 443);

  try {
    // http2 sessions connect through tls.connect / net.connect, refused above at the socket; the
    // wrapper only names the attempt in the record
    wrapOuter(require("http2"), "connect", "http2.connect");
  } catch (_) {
    /* http2 not available */
  }

  // ---- dgram ----------------------------------------------------------------------------
  try {
    const dgram = require("dgram");
    const origSend = dgram.Socket.prototype.send;
    dgram.Socket.prototype.send = function send(...args) {
      let address;
      let sawPort = false;
      for (const a of args) {
        if (typeof a === "function") break;
        if (sawPort && typeof a === "string") {
          address = a;
          break;
        }
        if (typeof a === "number") sawPort = true;
      }
      if (address !== undefined && !isLocal(address)) {
        const err = refuse("udp.send", address);
        const cb = args.find((a) => typeof a === "function");
        process.nextTick(() => (cb ? cb(err) : this.emit("error", err)));
        return;
      }
      return origSend.apply(this, args);
    };
    const origDConnect = dgram.Socket.prototype.connect;
    dgram.Socket.prototype.connect = function connect(port, address, cb) {
      if (typeof address === "string" && !isLocal(address)) {
        const err = refuse("udp.connect", fmt(address, port));
        const done = typeof cb === "function" ? cb : null;
        process.nextTick(() => (done ? done(err) : this.emit("error", err)));
        return;
      }
      return origDConnect.apply(this, arguments);
    };
  } catch (_) {
    /* dgram not available */
  }

  // ---- dns ------------------------------------------------------------------------------
  function isLocalName(name) {
    const h = clean(name);
    return !h || h === "localhost" || isLoopbackIp(h);
  }

  function lastCallback(args) {
    for (let i = args.length - 1; i >= 0; i--) if (typeof args[i] === "function") return args[i];
    return null;
  }

  function wrapDnsCallback(obj, name, kind, targetIndex) {
    const orig = obj[name];
    if (typeof orig !== "function") return;
    obj[name] = function (...args) {
      const target = args[targetIndex || 0];
      if (!isLocalName(target)) {
        const err = refuse(kind, clean(target));
        const cb = lastCallback(args);
        if (cb) process.nextTick(cb, err);
        return {};
      }
      return orig.apply(this, args);
    };
  }

  function wrapDnsPromise(obj, name, kind) {
    const orig = obj && obj[name];
    if (typeof orig !== "function") return;
    obj[name] = function (...args) {
      if (!isLocalName(args[0])) return Promise.reject(refuse(kind, clean(args[0])));
      return orig.apply(this, args);
    };
  }

  function dnsNames(obj) {
    return Object.getOwnPropertyNames(obj).filter(
      (n) => (n.startsWith("resolve") || n === "reverse") && typeof obj[n] === "function"
    );
  }

  wrapDnsCallback(dns, "lookup", "dns.lookup", 0);
  wrapDnsCallback(dns, "lookupService", "dns.reverse", 0);
  for (const n of dnsNames(dns)) wrapDnsCallback(dns, n, n === "reverse" ? "dns.reverse" : "dns.resolve", 0);
  if (dns.Resolver && dns.Resolver.prototype) {
    for (const n of dnsNames(dns.Resolver.prototype)) {
      wrapDnsCallback(dns.Resolver.prototype, n, n === "reverse" ? "dns.reverse" : "dns.resolve", 0);
    }
  }
  const dnsp = dns.promises;
  if (dnsp) {
    wrapDnsPromise(dnsp, "lookup", "dns.lookup");
    wrapDnsPromise(dnsp, "lookupService", "dns.reverse");
    for (const n of dnsNames(dnsp)) wrapDnsPromise(dnsp, n, n === "reverse" ? "dns.reverse" : "dns.resolve");
    if (dnsp.Resolver && dnsp.Resolver.prototype) {
      for (const n of dnsNames(dnsp.Resolver.prototype)) {
        wrapDnsPromise(dnsp.Resolver.prototype, n, n === "reverse" ? "dns.reverse" : "dns.resolve");
      }
    }
  }

  // ---- fetch / WebSocket ----------------------------------------------------------------
  if (typeof globalThis.fetch === "function") {
    const origFetch = globalThis.fetch;
    globalThis.fetch = function fetch(input, init) {
      let u = null;
      try {
        const raw = typeof input === "string" ? input : input && (input.href || input.url);
        u = new URL(String(raw));
      } catch (_) {
        u = null;
      }
      if (u && /^(https?|wss?):$/.test(u.protocol) && !isLocal(u.hostname)) {
        const err = refuse("fetch", u.host);
        return Promise.reject(new TypeError("fetch failed", { cause: err }));
      }
      return origFetch.apply(this, arguments);
    };
  }

  if (typeof globalThis.WebSocket === "function") {
    const OrigWS = globalThis.WebSocket;
    const GuardedWebSocket = function WebSocket(url, protocols) {
      let u = null;
      try {
        u = new URL(String(url));
      } catch (_) {
        u = null;
      }
      if (u && !isLocal(u.hostname)) throw refuse("websocket", u.host);
      return protocols === undefined ? new OrigWS(url) : new OrigWS(url, protocols);
    };
    GuardedWebSocket.prototype = OrigWS.prototype;
    Object.setPrototypeOf(GuardedWebSocket, OrigWS);
    globalThis.WebSocket = GuardedWebSocket;
  }

  // ---- child programs -------------------------------------------------------------------
  const CHROMIUM = new Set([
    "msedge", "msedge.exe", "chrome", "chrome.exe", "chromium", "chromium.exe", "chromium-browser",
    "google-chrome", "chrome-headless-shell", "chrome-headless-shell.exe", "brave", "brave.exe",
  ]);
  const CHROMIUM_FLAGS = [
    "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE localhost , EXCLUDE 127.0.0.1",
    "--proxy-server=http://127.0.0.1:9",
    "--proxy-bypass-list=localhost;127.0.0.1;[::1]",
    "--disable-background-networking",
    "--disable-component-update",
    "--no-pings",
    "--disable-domain-reliability",
    "--disable-sync",
    "--no-first-run",
    "--dns-prefetch-disable",
  ];
  // Edge signs a fresh profile in with the Windows account (OneAuth/WAM) and that stack connects to
  // Microsoft 365 endpoints outside Chromium's network service, so the resolver and proxy flags above
  // do not reach it. Observed with tools/offline_check.py (Edge 155); these features switch it off.
  const DISABLED_FEATURES = [
    "msImplicitSignin", "msOneAuthWAM", "msLoadOneAuthInBackground", "msEnableProfileAADAccountSSO",
    "msM365LinksImplicitSignin", "msImplicitSignInNetworkRetry",
  ];

  function programName(file) {
    return path.basename(String(file || "").replace(/^"|"$/g, ""));
  }

  function isChromium(file) {
    return CHROMIUM.has(programName(file).toLowerCase());
  }

  function chromiumArgs(args) {
    let list = Array.isArray(args) ? args.slice() : [];
    for (const flag of CHROMIUM_FLAGS) {
      const key = flag.split("=")[0];
      list = list.filter((a) => String(a).split("=")[0] !== key); // ours wins
      list.push(flag);
    }
    // Chromium reads only the last --disable-features: merge puppeteer's list with ours
    const features = [];
    list = list.filter((a) => {
      const s = String(a);
      if (!s.startsWith("--disable-features=")) return true;
      features.push(...s.slice("--disable-features=".length).split(",").filter(Boolean));
      return false;
    });
    for (const f of DISABLED_FEATURES) if (!features.includes(f)) features.push(f);
    list.push(`--disable-features=${features.join(",")}`);
    return list;
  }

  function child(file, flags) {
    emit({ kind: "child", program: programName(file), flags: Boolean(flags), pid: process.pid });
  }

  function wrapSpawnLike(name) {
    const orig = cp[name];
    if (typeof orig !== "function") return;
    cp[name] = function (file, args, ...rest) {
      let list = args;
      let tail = rest;
      if (!Array.isArray(args)) {
        list = [];
        tail = args === undefined ? rest : [args, ...rest];
      }
      if (isChromium(file)) {
        child(file, true);
        return orig.call(this, file, chromiumArgs(list), ...tail);
      }
      child(file, false);
      return orig.call(this, file, list, ...tail);
    };
  }
  ["spawn", "spawnSync", "execFile", "execFileSync"].forEach(wrapSpawnLike);

  const requireFlag = ["--require", GUARD_PATH];
  const origFork = cp.fork;
  if (typeof origFork === "function") {
    cp.fork = function fork(modulePath, args, options) {
      let list = args;
      let opts = options;
      if (!Array.isArray(args)) {
        opts = args;
        list = [];
      }
      opts = { ...(opts || {}) };
      const execArgv = Array.isArray(opts.execArgv) ? opts.execArgv.slice() : process.execArgv.slice();
      if (!execArgv.some((a, i) => (a === "--require" || a === "-r") && execArgv[i + 1] === GUARD_PATH)) {
        execArgv.unshift(...requireFlag);
      }
      opts.execArgv = execArgv;
      child("node (fork)", false);
      return origFork.call(this, modulePath, list, opts);
    };
  }

  // node children started through a shell or a path we do not see still load this guard
  const optsFlag = `--require "${GUARD_PATH.replace(/\\/g, "/")}"`;
  if (!String(process.env.NODE_OPTIONS || "").includes(GUARD_PATH.replace(/\\/g, "/"))) {
    process.env.NODE_OPTIONS = `${process.env.NODE_OPTIONS || ""} ${optsFlag}`.trim();
  }
  for (const k of Object.keys(process.env)) {
    if (/^(https?|all|ftp|wss?)_proxy$/i.test(k)) delete process.env[k];
  }

  Object.defineProperty(globalThis, KEY, {
    value: Object.freeze({
      version: 1,
      blocked,
      isLocal,
      isLocalListen,
      chromiumArgs,
      isChromium,
      CHROMIUM_FLAGS: CHROMIUM_FLAGS.slice(),
      DISABLED_FEATURES: DISABLED_FEATURES.slice(),
    }),
    enumerable: false,
  });

  Module.syncBuiltinESMExports();
})();
