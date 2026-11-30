"""In-process network guard: this program talks only to this PC (loopback).

Layer 1 of the offline guarantee (docs/OFFLINE_TEST.md). `install` adds a CPython audit hook
(sys.addaudithook, PEP 578). CPython calls it before the operating-system call of every socket
operation in this process, so a refusal happens before a packet is built:

  refused  socket.connect / connect_ex, sendto, sendmsg to a non-loopback address
           name resolution of a non-local host (getaddrinfo, gethostbyname(_ex), gethostbyaddr,
           getnameinfo); numeric IP literals need no lookup and are checked at connect time
           socket.bind to a non-loopback address (the server must never listen on the LAN)
           webbrowser.open / os.startfile of a non-loopback http(s) URL
  allowed  127.0.0.0/8, ::1, "localhost", an empty host meaning "this PC", non-INET families
  logged   child programs (subprocess.Popen, os.system/spawn/exec): program name and arguments
           with paths shortened to file names; never the environment or document text

A refusal raises `Blocked` (an OSError) in the calling thread; callers see an ordinary connection
error. asyncio's Windows proactor connects with ConnectEx/WSASendTo below the audit layer, so its
`connect`/`sendto` get the same check. Proxy variables are removed from the environment at install
time, so neither this process nor its children can route a request through a proxy on this PC.

Records: thread-safe counters, a ring buffer of the last 100 blocked attempts (time, kind, target,
caller module:function), JSONL lines in <home>/logs/netguard.log and `net.blocked` rows in the audit
table. The hook only appends to memory; a flusher thread writes the file and SQLite afterwards (never
inside the hook, so there is no re-entrancy). The hook cannot be removed once installed.
"""

from __future__ import annotations

import atexit
import collections
import errno
import ipaddress
import json
import os
import socket
import sqlite3
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

from . import config

RING_SIZE = 100
LOG_NAME = "netguard.log"
PROBE_ADDR = ("1.1.1.1", 443)  # deliberate-attempt targets: only ever used as blocked targets
PROBE_NAME = "example.com"
PROXY_VARS = ("http_proxy", "https_proxy", "all_proxy", "ftp_proxy", "ws_proxy", "wss_proxy")
# llama-server reads LLAMA_ARG_* variables; these ones would make it download a model.
DOWNLOAD_VARS = ("LLAMA_ARG_HF_REPO", "LLAMA_ARG_HFD_REPO", "LLAMA_ARG_HF_FILE", "LLAMA_ARG_HF_REPO_V",
                 "LLAMA_ARG_HF_FILE_V", "LLAMA_ARG_MODEL_URL", "LLAMA_ARG_DOCKER_REPO")


class Blocked(OSError):
    """A network operation that would leave this PC, refused in-process by the guard."""

    kind = "connect"
    target = ""


class ConnectBlocked(Blocked, ConnectionRefusedError):
    pass


class LookupBlocked(Blocked, socket.gaierror):
    pass


_lock = threading.RLock()
_flush_lock = threading.Lock()
_wake = threading.Event()
_installed = False
_installed_at: float | None = None
_total = 0
_by_kind: collections.Counter[str] = collections.Counter()
_recent: collections.deque[dict[str, Any]] = collections.deque(maxlen=RING_SIZE)
_pending: list[tuple[str | None, dict[str, Any]]] = []
_children: dict[str, dict[str, Any]] = {}
_removed_env: list[str] = []
_proactor_patched = False


# ---- decisions (pure, no side effects) -------------------------------------------------

def _text(host: Any) -> str:
    if isinstance(host, (bytes, bytearray)):
        host = bytes(host).decode("ascii", "replace")
    return str(host).strip().strip("[]").rstrip(".").lower()


def _ip(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        ip = ipaddress.ip_address(host.split("%", 1)[0])  # drop an IPv6 zone id
    except ValueError:
        return None
    if ip.version == 6 and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip


def is_local_host(host: Any, empty_is_local: bool = True) -> bool:
    """True for loopback addresses and "localhost". None/"" count as local when `empty_is_local`."""
    if host is None:
        return empty_is_local
    h = _text(host)
    if not h:
        return empty_is_local
    if h == "localhost":
        return True
    ip = _ip(h)
    return bool(ip is not None and ip.is_loopback)


def _connect_target_local(host: Any) -> bool:
    """Destination of connect/sendto. The unspecified address never leaves the host."""
    h = _text(host) if host is not None else ""
    if h in ("", "0.0.0.0", "::"):
        return True
    if h == "<broadcast>":
        return False
    return is_local_host(h, empty_is_local=True)


def _needs_lookup(host: Any) -> bool:
    """A name that the resolver would send to a DNS server (IP literals need no query)."""
    if host is None:
        return False
    h = _text(host)
    return bool(h) and h != "localhost" and _ip(h) is None


def would_block(kind: str, host: Any) -> bool:
    """Decision used by the hook and by the deliberate-attempt probes. kind: connect|lookup|bind."""
    if kind == "lookup":
        return _needs_lookup(host)
    if kind == "reverse":
        return not is_local_host(host, empty_is_local=True)
    if kind == "bind":
        return not is_local_host(host, empty_is_local=False)
    return not _connect_target_local(host)


def _fmt(host: Any, port: Any = None) -> str:
    h = _text(host) if host is not None else ""
    if port in (None, "", 0):
        return h or "(none)"
    return f"[{h}]:{port}" if ":" in h else f"{h}:{port}"


def _inet(sock: Any) -> bool:
    fam = getattr(sock, "family", None)
    return fam in (socket.AF_INET, socket.AF_INET6)


# ---- records ---------------------------------------------------------------------------

_SKIP_CALLERS = ("socket", "ssl", "asyncio", "selectors", "httpcore", "httpx", "anyio", "h11", "h2", "urllib",
                 "http.client", "docassist.netguard", "concurrent", "threading", "webbrowser", "subprocess",
                 "contextlib", "sniffio", "functools", "_weakrefset", "runpy")


def _caller() -> str:
    try:
        f = sys._getframe(2)
    except ValueError:
        return ""
    for _ in range(60):
        if f is None:
            break
        mod = f.f_globals.get("__name__", "") or ""
        if not any(mod == p or mod.startswith(p + ".") for p in _SKIP_CALLERS):
            return f"{mod}:{getattr(f.f_code, 'co_qualname', f.f_code.co_name)}"
        f = f.f_back
    return ""


def _current_home() -> str | None:
    """The data folder in use right now, read without creating settings."""
    s = config._settings  # noqa: SLF001 - read only; never instantiate settings inside the hook
    return str(s.home) if s is not None else None


def _record(kind: str, target: str, source: str = "python", caller: str = "", detail: str = "") -> dict[str, Any]:
    global _total
    now = time.time()
    rec = {
        "ts": round(now, 3),
        "time": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)),
        "kind": kind,
        "target": target[:200],
        "source": source,
        "caller": caller[:200],
        "result": "blocked",
    }
    if detail:
        rec["detail"] = detail[:200]
    with _lock:
        _total += 1
        _by_kind[kind] += 1
        _recent.append(rec)
        _pending.append((_current_home(), rec))
    _wake.set()
    return rec


def record_external(kind: str, target: str, source: str = "node", caller: str = "") -> dict[str, Any]:
    """Record a blocked attempt reported by another guard layer (the node preload guard)."""
    name = kind if kind.startswith(source + ".") else f"{source}.{kind}"
    return _record(name, str(target), source=source, caller=caller)


def _shorten_path(s: str) -> str:
    return "…" + os.sep + os.path.basename(s.rstrip("\\/"))


def _short_arg(a: Any) -> str:
    """An argument for the record: paths shrink to their file name (no folders, no user names)."""
    s = os.fsdecode(a) if isinstance(a, (bytes, os.PathLike)) else str(a)
    if "://" not in s and ("\\" in s or "/" in s):
        if s.startswith("-") and "=" in s:
            k, _, v = s.partition("=")
            s = f"{k}={_shorten_path(v)}"
        elif not s.startswith("-"):
            s = _shorten_path(s)
    return s[:80]


def note_child(program: str, args: list[Any] | None = None, source: str = "python", **extra: Any) -> None:
    """Remember a child program (name + shortened arguments) for the record."""
    name = os.path.basename(str(program or "").strip('"')) or "(unknown)"
    shown = [_short_arg(a) for a in (args or [])[:24]]
    now = time.time()
    with _lock:
        key = f"{source}:{name.lower()}"
        ent = _children.get(key)
        if ent is None:
            ent = _children[key] = {"program": name, "source": source, "count": 0, "first": now}
        ent["count"] += 1
        ent["last"] = now
        ent["last_args"] = shown
        ent.update({k: v for k, v in extra.items() if v is not None})
        _pending.append((_current_home(), {"ts": round(now, 3),
                                           "time": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)),
                                           "kind": "child", "program": name, "source": source, "args": shown,
                                           **{k: v for k, v in extra.items() if v is not None}}))
    _wake.set()


def _block(kind: str, target: str, lookup: bool = False) -> None:
    _record(kind, target, caller=_caller())
    msg = f"docassist offline guard refused {kind} to {target} (this program works on this PC only)"
    exc: Blocked = LookupBlocked(socket.EAI_NONAME, msg) if lookup else ConnectBlocked(errno.ECONNREFUSED, msg)
    exc.kind, exc.target = kind, target
    raise exc


# ---- the audit hook ----------------------------------------------------------------------

def _on_connect(args: tuple) -> None:
    sock, addr = args[0], args[1]
    if not _inet(sock) or not isinstance(addr, tuple) or not addr:
        return
    if not _connect_target_local(addr[0]):
        _block("connect", _fmt(addr[0], addr[1] if len(addr) > 1 else None))


def _on_send(kind: str) -> Callable[[tuple], None]:
    def check(args: tuple) -> None:
        sock, addr = args[0], args[1] if len(args) > 1 else None
        if addr is None or not _inet(sock) or not isinstance(addr, tuple) or not addr:
            return
        if not _connect_target_local(addr[0]):
            _block(kind, _fmt(addr[0], addr[1] if len(addr) > 1 else None))
    return check


def _on_bind(args: tuple) -> None:
    sock, addr = args[0], args[1]
    if not _inet(sock) or not isinstance(addr, tuple) or not addr:
        return
    if not is_local_host(addr[0], empty_is_local=False):
        _block("bind", _fmt(addr[0] if addr[0] else "0.0.0.0", addr[1] if len(addr) > 1 else None))


def _on_getaddrinfo(args: tuple) -> None:
    host = args[0]
    if _needs_lookup(host):
        _block("dns", _fmt(host, args[1] if len(args) > 1 else None), lookup=True)


def _on_gethostbyname(args: tuple) -> None:
    if _needs_lookup(args[0]):
        _block("dns", _fmt(args[0]), lookup=True)


def _on_reverse(args: tuple) -> None:
    target = args[0]
    host = target[0] if isinstance(target, tuple) and target else target
    if not is_local_host(host, empty_is_local=True):
        _block("dns.reverse", _fmt(host), lookup=True)


def _url_host(url: Any) -> tuple[str, str] | None:
    from urllib.parse import urlsplit

    try:
        s = os.fsdecode(url) if isinstance(url, (bytes, os.PathLike)) else str(url)
        parts = urlsplit(s.strip())
    except Exception:  # noqa: BLE001
        return None
    if parts.scheme.lower() not in ("http", "https", "ws", "wss", "ftp"):
        return None
    return parts.scheme.lower(), parts.hostname or ""


def _on_browser(args: tuple) -> None:
    got = _url_host(args[0]) if args else None
    if got and not is_local_host(got[1], empty_is_local=False):
        _block("browser", f"{got[0]}://{got[1]}")


def split_cmdline(s: str) -> list[str]:
    """Split a Windows command line like the C runtime does (subprocess audits the joined string)."""
    out: list[str] = []
    buf: list[str] = []
    quoted = have = False
    i, n = 0, len(s)
    while i < n:
        c = s[i]
        if c == "\\":
            j = i
            while j < n and s[j] == "\\":
                j += 1
            count = j - i
            if j < n and s[j] == '"':
                buf.append("\\" * (count // 2))
                if count % 2:
                    buf.append('"')
                    j += 1
                i = j
            else:
                buf.append("\\" * count)
                i = j
            have = True
            continue
        if c == '"':
            quoted = not quoted
            have = True
        elif c in " \t" and not quoted:
            if have:
                out.append("".join(buf))
                buf, have = [], False
        else:
            buf.append(c)
            have = True
        i += 1
    if have:
        out.append("".join(buf))
    return out


def _hide_scripts(argv: list[Any]) -> list[Any]:
    """Inline scripts (node -e, python -c) are code, not useful in the record: keep only a marker."""
    out: list[Any] = []
    hide = False
    for a in argv:
        if hide:
            out.append("(script)")
            hide = False
            continue
        out.append(a)
        hide = str(a) in ("-e", "--eval", "-p", "--print", "-c")
    return out


def _on_popen(args: tuple) -> None:
    executable, argv = args[0], args[1]
    if isinstance(argv, (str, bytes)):
        argv_list: list[Any] = split_cmdline(os.fsdecode(argv)) if os.name == "nt" else os.fsdecode(argv).split()
    else:
        argv_list = list(argv or [])
    argv_list = _hide_scripts(argv_list)
    program = executable or (argv_list[0] if argv_list else "")
    note_child(os.fsdecode(program) if isinstance(program, (bytes, os.PathLike)) else str(program),
               argv_list[1:])


def _on_system(args: tuple) -> None:
    cmd = os.fsdecode(args[0]) if args else ""
    parts = cmd.split()
    note_child(parts[0] if parts else "(shell)", parts[1:])


def _on_spawn_exec(index_path: int, index_args: int) -> Callable[[tuple], None]:
    def log(args: tuple) -> None:
        path = args[index_path] if len(args) > index_path else ""
        argv = list(args[index_args] or []) if len(args) > index_args else []
        note_child(os.fsdecode(path), argv[1:])
    return log


_WATCH: dict[str, Callable[[tuple], None]] = {
    "socket.connect": _on_connect,
    "socket.sendto": _on_send("sendto"),
    "socket.sendmsg": _on_send("sendmsg"),
    "socket.bind": _on_bind,
    "socket.getaddrinfo": _on_getaddrinfo,
    "socket.gethostbyname": _on_gethostbyname,
    "socket.gethostbyaddr": _on_reverse,
    "socket.getnameinfo": _on_reverse,
    "webbrowser.open": _on_browser,
    "os.startfile": _on_browser,
    "os.startfile/2": _on_browser,
    "subprocess.Popen": _on_popen,
    "os.system": _on_system,
    "os.spawn": _on_spawn_exec(1, 2),
    "os.exec": _on_spawn_exec(0, 1),
    "os.posix_spawn": _on_spawn_exec(0, 1),
}


def _hook(event: str, args: tuple) -> None:
    handler = _WATCH.get(event)
    if handler is None:
        return
    if event.startswith(("subprocess.", "os.system", "os.spawn", "os.exec", "os.posix_spawn")):
        try:
            handler(args)
        except Exception:  # noqa: BLE001 - logging a child must never stop it
            pass
        return
    try:
        handler(args)  # raises Blocked: the operation is refused before the system call
    except Blocked:
        raise
    except Exception:  # noqa: BLE001 - an unreadable network target is refused, never let through
        _block("unknown", event)


# ---- asyncio proactor (Windows): ConnectEx/WSASendTo bypass the audit layer --------------

def _patch_proactor() -> None:
    global _proactor_patched
    if _proactor_patched or os.name != "nt":
        return
    try:
        from asyncio import windows_events
    except ImportError:  # pragma: no cover - non-Windows
        return
    proactor = windows_events.IocpProactor
    orig_connect, orig_sendto = proactor.connect, proactor.sendto

    def connect(self, conn, address):  # noqa: ANN001
        if _inet(conn) and isinstance(address, tuple) and address and not _connect_target_local(address[0]):
            _block("connect", _fmt(address[0], address[1] if len(address) > 1 else None))
        return orig_connect(self, conn, address)

    def sendto(self, conn, buf, flags=0, addr=None):  # noqa: ANN001
        if addr is not None and _inet(conn) and isinstance(addr, tuple) and addr \
                and not _connect_target_local(addr[0]):
            _block("sendto", _fmt(addr[0], addr[1] if len(addr) > 1 else None))
        return orig_sendto(self, conn, buf, flags, addr)

    connect.__wrapped__ = orig_connect  # type: ignore[attr-defined]
    sendto.__wrapped__ = orig_sendto  # type: ignore[attr-defined]
    proactor.connect, proactor.sendto = connect, sendto
    _proactor_patched = True


# ---- install / flush / status --------------------------------------------------------------

def _scrub_env() -> None:
    """Children inherit this environment: no proxies, no model-download variables, and llama-server's
    own offline switch (`--offline`, "prevents network access") turned on."""
    for k in list(os.environ):
        if k.lower() in PROXY_VARS or k.upper() in DOWNLOAD_VARS:
            os.environ.pop(k, None)
            if k not in _removed_env:
                _removed_env.append(k)
    os.environ["LLAMA_ARG_OFFLINE"] = "1"


def install() -> bool:
    """Install the guard once per process. Returns True when this call installed it."""
    global _installed, _installed_at
    with _lock:
        if _installed:
            return False
        _scrub_env()
        _patch_proactor()
        sys.addaudithook(_hook)
        _installed = True
        _installed_at = time.time()
    threading.Thread(target=_flusher, name="docassist-netguard-flush", daemon=True).start()
    atexit.register(flush)
    return True


def installed() -> bool:
    return _installed


def _flusher() -> None:
    while True:
        _wake.wait(2.0)
        _wake.clear()
        if _pending:
            time.sleep(0.2)  # batch bursts
            flush()


def _write_audit(db: Path, rows: list[dict[str, Any]]) -> None:
    from . import store

    cur = config._settings  # noqa: SLF001
    if cur is not None and Path(cur.db_path) == db:
        for r in rows:
            store.audit("net.blocked", None, r["target"], actor="system", kind=r["kind"], source=r["source"],
                        caller=r.get("caller", ""), at=r["time"])
        return
    conn = sqlite3.connect(db, timeout=5)
    try:
        for r in rows:
            conn.execute(
                "INSERT INTO audit(ts, actor, action, case_id, target, detail_json) VALUES (?,?,?,?,?,?)",
                (r["ts"], "system", "net.blocked", None, r["target"],
                 json.dumps({"kind": r["kind"], "source": r["source"], "caller": r.get("caller", ""),
                             "at": r["time"]}, ensure_ascii=False)),
            )
        conn.commit()
    finally:
        conn.close()


def flush() -> int:
    """Write pending records to <home>/logs/netguard.log (JSONL) and blocked ones to the audit table."""
    with _flush_lock:
        with _lock:
            items = list(_pending)
            _pending.clear()
        if not items:
            return 0
        fallback = None
        by_home: dict[str, list[dict[str, Any]]] = {}
        for home, rec in items:
            if home is None:
                if fallback is None:
                    try:
                        fallback = str(config.get_settings().home)
                    except Exception:  # noqa: BLE001
                        fallback = ""
                home = fallback
            if home:
                by_home.setdefault(home, []).append(rec)
        for home, recs in by_home.items():
            h = Path(home)
            try:
                (h / "logs").mkdir(parents=True, exist_ok=True)
                with open(h / "logs" / LOG_NAME, "a", encoding="utf-8") as f:
                    for r in recs:
                        f.write(json.dumps(r, ensure_ascii=False) + "\n")
            except OSError:
                pass
            blocked = [r for r in recs if r.get("result") == "blocked"]
            db = h / "docassist.sqlite3"
            if blocked and db.exists():
                try:
                    _write_audit(db, blocked)
                except Exception:  # noqa: BLE001 - a busy or removed database must not break the app
                    pass
        return len(items)


def status() -> dict[str, Any]:
    """Guard state for /api/netguard and the reports."""
    flush()
    with _lock:
        recent = list(_recent)[::-1]
        children = sorted(_children.values(), key=lambda c: -c.get("last", 0))
        return {
            "installed": _installed,
            "installed_at": _installed_at,
            "blocked_total": _total,
            "by_kind": dict(_by_kind),
            "recent": recent,
            "children": [dict(c) for c in children],
            "proxy_env_removed": list(_removed_env),
            "proactor_patched": _proactor_patched,
        }


# ---- deliberate attempts (self-test) ------------------------------------------------------

def _blocked_in_chain(exc: BaseException | None) -> Blocked | None:
    seen = 0
    while exc is not None and seen < 12:
        if isinstance(exc, Blocked):
            return exc
        exc = exc.__cause__ or exc.__context__
        seen += 1
    return None


def _attempt(name: str, label: str, kind: str, host: Any, fn: Callable[[], Any]) -> dict[str, Any]:
    """Run one deliberate external attempt. It must be refused by the guard inside this process."""
    out: dict[str, Any] = {"name": name, "target": label}
    if not _installed or not would_block(kind, host):
        out.update(result="skipped", ok=False,
                   note="차단 장치가 켜져 있지 않아 시도하지 않았습니다. 프로그램을 다시 시작한 뒤 점검하세요.")
        return out
    before = _total
    t0 = time.perf_counter()
    try:
        fn()
    except Exception as e:  # noqa: BLE001 - classify every outcome
        blocked = _blocked_in_chain(e)
        if blocked is not None:
            out.update(result="blocked", ok=True, by=f"{blocked.kind} {blocked.target}")
        else:
            out.update(result="failed_other", ok=False, error=type(e).__name__)
    else:
        out.update(result="not_blocked", ok=False)
    out["ms"] = round((time.perf_counter() - t0) * 1000, 1)
    out["recorded"] = _total > before
    out["ok"] = bool(out["ok"] and out["recorded"])
    return out


def probe_python() -> list[dict[str, Any]]:
    """Deliberate external attempts from Python. Each is refused before any packet is sent."""
    host, port = PROBE_ADDR

    def tcp() -> None:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(3)
            s.connect((host, port))

    def dns() -> None:
        socket.getaddrinfo(PROBE_NAME, 443)

    def udp() -> None:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.sendto(b"\0", (host, 53))

    def http() -> None:
        import httpx

        with httpx.Client(trust_env=False, timeout=5) as c:
            c.get(f"https://{PROBE_NAME}/")

    def aio() -> None:
        import asyncio

        async def go() -> None:
            await asyncio.wait_for(asyncio.open_connection(host, port), 5)

        asyncio.run(go())

    def lan_bind() -> None:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("0.0.0.0", 0))

    return [
        _attempt("py_connect", f"{host}:{port}", "connect", host, tcp),
        _attempt("py_dns", PROBE_NAME, "lookup", PROBE_NAME, dns),
        _attempt("py_httpx", f"https://{PROBE_NAME}/", "lookup", PROBE_NAME, http),
        _attempt("py_asyncio", f"{host}:{port}", "connect", host, aio),
        _attempt("py_udp", f"{host}:53", "connect", host, udp),
        _attempt("py_bind_lan", "0.0.0.0:0", "bind", "0.0.0.0", lan_bind),
    ]


PROBE_LABELS = {
    "py_connect": "Python 소켓 연결",
    "py_dns": "Python 이름 조회(DNS)",
    "py_httpx": "Python HTTPS 요청(httpx)",
    "py_asyncio": "Python 비동기 연결(asyncio)",
    "py_udp": "Python UDP 전송",
    "py_bind_lan": "Python 외부 대기(LAN 바인드)",
    "node_fetch": "문서 엔진(node) fetch",
    "node_connect": "문서 엔진(node) 소켓 연결",
    "node_dns": "문서 엔진(node) 이름 조회",
    "node_https": "문서 엔진(node) HTTPS 요청",
}


def probe_all() -> list[dict[str, Any]]:
    """Python attempts plus the node preload guard attempts (kordoc_bridge)."""
    results = probe_python()
    try:
        from . import kordoc_bridge

        results += kordoc_bridge.probe_node_guard()
    except Exception:  # noqa: BLE001 - reported as one failed row
        results.append({"name": "node_guard", "target": "node", "result": "failed_other", "ok": False,
                        "note": "문서 엔진(node)을 실행하지 못했습니다. 배포본의 vendor 폴더를 확인하세요."})
    for r in results:
        r["title"] = PROBE_LABELS.get(r["name"], r["name"])
    flush()
    return results
