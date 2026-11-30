"""Client for the local judgment model server (llama-server, or any OpenAI-compatible server).

Two endpoints are supported:
  api="chat"   -> POST {base}/chat/completions with logprobs/top_logprobs (OpenAI-compatible)
  api="native" -> POST {root}/completion with n_probs (llama-server native), prompt built with
                  {root}/apply-template so the model's own chat template is used.

Rules enforced here (see docs/ARCHITECTURE.md):
  - Loopback only: any base URL whose host is not 127.0.0.0/8, ::1 or localhost is refused
    before a socket is opened. Proxy environment variables are ignored (trust_env=False) so a
    system proxy can never route a request off this PC.
  - The choice answer is constrained to the allowed letters with a GBNF grammar, so the reply is
    always exactly one letter whatever the prompt (or a document inside it) says.
  - Choice probabilities come from the first generated token's top log-probabilities and are
    renormalised over the allowed letters (other tokens, e.g. " A" variants or Korean words, are
    either merged into their letter or dropped).
  - Same input, same probabilities. A plain call never reuses the server's prompt cache. The judge's
    calls (choose_letter_reusing) do reuse the part of the prompt they share, but always in one canonical
    form, so a call's result does not depend on what ran before it (see choose_letter_reusing).
"""

from __future__ import annotations

import ipaddress
import math
import os
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Callable, Iterator
from urllib.parse import urlsplit

import httpx

from .config import get_settings

DEFAULT_TIMEOUT = float(os.environ.get("DOCASSIST_LLM_TIMEOUT", "60"))
DEFAULT_API = os.environ.get("DOCASSIST_LLM_API", "chat")  # chat | native
# llama-server returns the pre-grammar distribution of the first token, cut to the top N. 100 keeps every
# answer letter in the list in practice; `unseen_slack` bounds whatever is still cut off.
TOP_N = 100
# Hybrid models think first unless the template is told not to; the answer letter must be the
# first generated token. Templates that do not know the switch ignore it.
TEMPLATE_KWARGS = {"enable_thinking": False}
# On Windows a refused loopback connect takes ~2 s (SYN retries). A listening loopback server
# accepts within microseconds, so a short connect timeout is safe; after a failure the client
# answers "offline" without connecting for OFFLINE_HOLD seconds.
CONNECT_TIMEOUT = 1.0
OFFLINE_HOLD = 10.0


class LLMError(RuntimeError):
    """The model server answered, but not usefully. `reason` is a short Korean line for the UI."""

    def __init__(self, reason: str, detail: str = "", status: int | None = None) -> None:
        super().__init__(detail or reason)
        self.reason = reason
        self.detail = detail
        self.status = status  # HTTP status when the server answered with an error


class _NoReuse(Exception):
    """The server cannot show that the canonical prefix state holds: use plain calls (llm internal)."""


class LLMOffline(LLMError):
    """No model server is reachable (not started, still loading, or stopped)."""


class NonLoopbackURL(ValueError):
    """Raised for a model URL that would leave this PC."""


def is_loopback_host(host: str | None) -> bool:
    if not host:
        return False
    h = host.strip("[]").lower()
    if h == "localhost":
        return True
    try:
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        return False


def ensure_loopback(url: str) -> str:
    """Return the URL without a trailing slash, or raise NonLoopbackURL."""
    parts = urlsplit(url.strip())
    if parts.scheme not in ("http", "https") or not is_loopback_host(parts.hostname):
        raise NonLoopbackURL(f"model server URL must be loopback (127.0.0.1): {url!r}")
    if parts.username or parts.password:
        raise NonLoopbackURL("model server URL must not carry credentials")
    return url.strip().rstrip("/")


def letter_grammar(letters: list[str]) -> str:
    """GBNF grammar that allows exactly one of the given letters."""
    return "root ::= " + " | ".join(f'"{x}"' for x in letters)


@dataclass
class ChoiceResult:
    letter: str | None                 # argmax among the allowed letters (None when no letter had mass)
    probs: dict[str, float]            # renormalised over the allowed letters (sums to 1 when mass > 0)
    raw_text: str                      # what the server generated
    mass: float                        # probability mass of the allowed letters before renormalising
    latency_ms: float
    timings: dict[str, Any] = field(default_factory=dict)   # server-reported (llama-server `timings`)
    endpoint: str = "chat"
    slack: float = 0.0                 # most mass the cut-off list could hide for the other letters


def _entries_from_chat(data: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
    choice = (data.get("choices") or [{}])[0]
    text = ((choice.get("message") or {}).get("content")) or choice.get("text") or ""
    content = ((choice.get("logprobs") or {}).get("content")) or []
    if not content:
        return text, []
    first = content[0]
    tops = list(first.get("top_logprobs") or [])
    if first.get("token") is not None and first.get("logprob") is not None:
        tops.append({"token": first["token"], "logprob": first["logprob"], "generated": True})
    return text, tops


def _entries_from_native(data: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
    text = data.get("content") or ""
    cps = data.get("completion_probabilities") or []
    if not cps:
        return text, []
    first = cps[0]
    if "top_logprobs" in first:  # current llama-server format
        tops = list(first.get("top_logprobs") or [])
        if first.get("token") is not None and first.get("logprob") is not None:
            tops.append({"token": first["token"], "logprob": first["logprob"], "generated": True})
        return text, tops
    # older llama-server format: {"content": "A", "probs": [{"tok_str": "A", "prob": 0.9}]}
    tops = []
    for p in first.get("probs") or []:
        prob = p.get("prob")
        if prob and prob > 0:
            tops.append({"token": p.get("tok_str", ""), "logprob": math.log(prob)})
    return text, tops


def renormalise(entries: list[dict[str, Any]], letters: list[str]) -> tuple[dict[str, float], float]:
    """Merge token variants of each letter (``"A"``, ``" A"``) and renormalise over the letters.

    Each distinct token string counts once (the chosen token may also appear in the top list).
    Returns (probs per letter, raw mass of the letters).
    """
    seen: dict[str, float] = {}
    for e in entries:
        tok = e.get("token")
        lp = e.get("logprob")
        if tok is None or lp is None:
            continue
        seen.setdefault(tok, float(lp))
    raw = {x: 0.0 for x in letters}
    for tok, lp in seen.items():
        key = tok.strip()
        if key in raw:
            raw[key] += math.exp(lp)
    mass = sum(raw.values())
    if mass <= 0:
        return {x: 0.0 for x in letters}, 0.0
    return {x: raw[x] / mass for x in letters}, mass


def unseen_slack(entries: list[dict[str, Any]], letters: list[str], chosen: str | None, top_n: int = TOP_N) -> float:
    """Upper bound on the probability the top-N list did not show for the letters other than `chosen`.

    Every token missing from the list is at most as likely as the least likely token in it. Each letter
    other than the chosen one counts its bare and space-prefixed forms ("B", " B") that were not seen.
    Dividing the chosen letter's mass by (mass + slack) gives its lowest possible renormalised value.
    A list shorter than the requested size was not cut (the server had nothing more to show): no slack."""
    listed: dict[str, float] = {}  # the server's top-N list only: the generated token is appended after it
    for e in entries:                # and may lie far below the list's cut-off (round-3 review)
        tok, lp = e.get("token"), e.get("logprob")
        if tok is not None and lp is not None and not e.get("generated"):
            listed.setdefault(tok, float(lp))
    # "Was the list cut?" counts the server's entries, not distinct strings: several byte tokens of an
    # incomplete UTF-8 character can arrive with the same (often empty) text.
    entries_listed = sum(1 for e in entries if e.get("token") is not None and not e.get("generated"))
    if not listed or entries_listed < top_n:
        return 0.0
    floor = math.exp(min(listed.values()))
    seen = listed.keys() | {e.get("token") for e in entries if e.get("token") is not None}
    missing = sum(1 for x in letters if x != chosen for form in (x, " " + x) if form not in seen)
    return missing * floor


def lower_bound(res: "ChoiceResult") -> float:
    """The chosen letter's renormalised probability if every hidden form of the others were as large as allowed."""
    if res.letter is None or res.mass <= 0:
        return 0.0
    return res.probs[res.letter] * res.mass / (res.mass + res.slack)


class LLMClient:
    def __init__(self, base_url: str, model: str = "local-judge", timeout: float = DEFAULT_TIMEOUT,
                 api: str = DEFAULT_API, transport: httpx.BaseTransport | None = None) -> None:
        self.base_url = ensure_loopback(base_url)
        self.root = self.base_url[:-3] if self.base_url.endswith("/v1") else self.base_url
        self.model = model
        self.api = api if api in ("chat", "native") else "chat"
        self._http = httpx.Client(timeout=httpx.Timeout(timeout, connect=CONNECT_TIMEOUT), trust_env=False,
                                  follow_redirects=False, transport=transport)
        self._offline_until = 0.0
        # choose_letter_reusing: one request sequence at a time on this client, the head it last left in
        # the server's slot, and whether the server has the endpoints it needs
        self._lock = threading.RLock()
        self._head: list[int] | None = None
        self._reuse_ok = True
        # The app's own client reuses the cache only on a server this program started (with --cache-ram 0):
        # set by get_client from the hook model_server installs. None = no check (tests, evaluation tools).
        self.own_server: Callable[[], bool] | None = None

    def close(self) -> None:
        self._http.close()

    def reset(self) -> None:
        """Forget a remembered offline state (e.g. right after the model server was started)."""
        self._offline_until = 0.0

    # ---- transport -------------------------------------------------------
    def _post(self, url: str, body: dict[str, Any]) -> dict[str, Any]:
        if time.monotonic() < self._offline_until:
            raise LLMOffline("판정 모델 미연결", "offline (remembered)")
        try:
            r = self._http.post(url, json=body)
        except (httpx.ConnectError, httpx.ConnectTimeout) as e:
            self._offline_until = time.monotonic() + OFFLINE_HOLD
            raise LLMOffline("판정 모델 미연결", repr(e)) from e
        except httpx.TimeoutException as e:
            raise LLMError("판정 모델 응답 시간 초과", repr(e)) from e
        except httpx.HTTPError as e:
            raise LLMOffline("판정 모델 미연결", repr(e)) from e
        if r.status_code == 503:
            raise LLMOffline("판정 모델 준비 중", r.text[:200])
        if r.status_code >= 400:
            raise LLMError("판정 모델 오류", f"HTTP {r.status_code}: {r.text[:300]}", status=r.status_code)
        try:
            return r.json()
        except ValueError as e:
            raise LLMError("판정 모델 응답을 읽지 못함", r.text[:300]) from e

    def health(self) -> dict[str, Any]:
        """{ok, state: ready|loading|offline|error, detail}. Never raises."""
        try:
            r = self._http.get(self.root + "/health", timeout=httpx.Timeout(3.0, connect=CONNECT_TIMEOUT))
        except httpx.HTTPError as e:
            self._offline_until = time.monotonic() + OFFLINE_HOLD
            return {"ok": False, "state": "offline", "detail": type(e).__name__}
        if r.status_code == 200:
            self._offline_until = 0.0
            return {"ok": True, "state": "ready", "detail": ""}
        if r.status_code == 503:
            return {"ok": False, "state": "loading", "detail": "loading model"}
        if r.status_code == 404:  # plain OpenAI-compatible server without /health
            try:
                m = self._http.get(self.base_url + "/models", timeout=3.0)
                if m.status_code == 200:
                    return {"ok": True, "state": "ready", "detail": ""}
            except httpx.HTTPError:
                pass
        return {"ok": False, "state": "error", "detail": f"HTTP {r.status_code}"}

    # ---- choice ----------------------------------------------------------
    def choose_letter(self, messages: list[dict[str, str]], letters: list[str], top_n: int = TOP_N,
                      cache_prompt: bool = False) -> ChoiceResult:
        """Ask for exactly one of `letters`; return renormalised choice probabilities.

        The prompt cache is off by default: reusing KV state computed in another batch shifts the
        logits slightly (observed 0.75 vs 0.91 on the same prompt), and a judge must give the same
        probabilities for the same input. Prompt processing is ~5k tokens/s on the GPU anyway."""
        grammar = letter_grammar(letters)
        with self._lock:
            self._head = None  # this request replaces whatever the slot held
            t0 = time.perf_counter()
            if self.api == "native":
                prompt = self._apply_template(messages)
                data = self._post(self.root + "/completion", {
                    "prompt": prompt, "n_predict": 1, "n_probs": top_n, "temperature": 0.0,
                    "grammar": grammar, "cache_prompt": cache_prompt,
                })
                text, entries = _entries_from_native(data)
            else:
                data = self._post(self.base_url + "/chat/completions", {
                    "model": self.model, "messages": messages, "max_tokens": 1, "temperature": 0.0,
                    "logprobs": True, "top_logprobs": top_n, "grammar": grammar, "cache_prompt": cache_prompt,
                    "chat_template_kwargs": TEMPLATE_KWARGS,
                })
                text, entries = _entries_from_chat(data)
            latency = (time.perf_counter() - t0) * 1000
        return _choice(text, entries, letters, top_n, latency, data.get("timings") or {}, self.api)

    def choose_letter_reusing(self, messages: list[dict[str, str]], letters: list[str], split: str,
                              top_n: int = TOP_N) -> ChoiceResult:
        """choose_letter for many calls that share the start of their prompt (the judge's items of a case).

        The rendered prompt is cut where `split` first occurs. The head (before it) stays in the server's KV
        cache, so a second call with the same head only processes the rest. Reusing a cache naively makes a
        result depend on what ran before (KV computed in another batch shifts the logits: one item gave
        0.72 / 0.76 / 0.80 for the same prompt), so the head is always put there in one canonical form:
          A1  head[:-1] from scratch (cache_prompt false)        only when the slot does not hold it
          A2  head with the cache: its last token is evaluated alone, and the slot is cut back to the head
          B   head + rest with the cache: the rest is evaluated in one go, the answer letter read as usual
        A2 must report exactly one new token on top of len(head) - 1 cached ones, and B exactly len(rest) new
        tokens on top of the whole head; otherwise something else used the server in between (or it restored
        an older full prompt), the answer is thrown away and A1 + A2 + B are redone once, then it is an error.
        The app's client does this only on the llama-server this program started (own_server); on someone
        else's server it makes plain calls. Only a missing endpoint (404/405/501) or timings without cache
        counts switch reuse off; any other error (also an unreadable answer) fails just that item. Measured on llama.cpp b12024 (CPU and
        Vulkan): bit-identical probabilities per item in any order, after repeats and after an unrelated
        request; about a third less prompt processing per case. Needs llama-server's /apply-template,
        /tokenize and /completion and the server started with --cache-ram 0 (model_server does), so an
        older full prompt is never restored from RAM. Without those endpoints, or without `split` in the
        prompt, it is plain choose_letter (no cache)."""
        if not self._reuse_ok or (self.own_server is not None and not self.own_server()):
            return self.choose_letter(messages, letters, top_n)
        with self._lock:
            t0 = time.perf_counter()
            try:
                prompt = self._render(messages)
                at = prompt.find(split)
                if at <= 0:
                    return self.choose_letter(messages, letters, top_n)
                head = self._tokenize(prompt[:at], add_special=True)
                rest = self._tokenize(prompt[at:], add_special=False)
            except LLMOffline:
                raise
            except LLMError as e:
                if e.status not in _MISSING_ENDPOINT:
                    raise  # a request-specific or unreadable answer: this item defers, reuse stays on
                self._reuse_ok = False  # not llama-server (or too old): plain calls from now on
                return self.choose_letter(messages, letters, top_n)
            if len(head) < 2 or not rest:
                return self.choose_letter(messages, letters, top_n)
            prefix_n = 0
            try:
                for attempt in range(2):
                    data, n = self._head_then_answer(head, rest, letters, top_n, rebuild=bool(attempt))
                    prefix_n += n
                    if data is not None:
                        break
                else:
                    raise LLMError("판정 모델 캐시 상태를 맞추지 못함", "prefix or answer check failed twice")
            except _NoReuse:
                self._head = None
                return self.choose_letter(messages, letters, top_n)
            except LLMError:
                self._head = None
                raise
            text, entries = _entries_from_native(data)
            timings = dict(data.get("timings") or {})
            timings["prefix_prompt_n"] = prefix_n
            latency = (time.perf_counter() - t0) * 1000
        return _choice(text, entries, letters, top_n, latency, timings, "native-reuse")

    def _head_then_answer(self, head: list[int], rest: list[int], letters: list[str], top_n: int,
                          rebuild: bool) -> tuple[dict[str, Any] | None, int]:
        """One A1?/A2/B round (caller holds the lock). Returns (B's answer, head tokens processed); the answer is
        None when A2 or B shows the slot was not in the canonical state (something else used the server)."""
        processed = 0
        if rebuild or self._head != head:
            self._head = None
            a1 = self._post(self.root + "/completion", {"prompt": head[:-1], "n_predict": 0, "cache_prompt": False})
            processed += int((a1.get("timings") or {}).get("prompt_n") or 0)
        a2 = self._post(self.root + "/completion", {"prompt": head, "n_predict": 0, "cache_prompt": True})
        t2 = a2.get("timings") or {}
        if not isinstance(t2.get("prompt_n"), int) or not isinstance(t2.get("cache_n"), int):
            # the server does not report its cache use, so the canonical state cannot be checked
            self._reuse_ok = False
            raise _NoReuse()
        processed += t2["prompt_n"]
        if (t2["prompt_n"], t2["cache_n"]) != (1, len(head) - 1):
            self._head = None
            return None, processed
        self._head = head
        data = self._post(self.root + "/completion", {
            "prompt": head + rest, "n_predict": 1, "n_probs": top_n, "temperature": 0.0,
            "grammar": letter_grammar(letters), "cache_prompt": True,
        })
        tb = data.get("timings") or {}
        if (tb.get("prompt_n"), tb.get("cache_n")) != (len(rest), len(head)):
            # another client changed the slot between A2 and B, or the server restored an older full prompt:
            # this answer was computed on a non-canonical state and is thrown away
            self._head = None
            return None, processed
        return data, processed

    def _render(self, messages: list[dict[str, str]]) -> str:
        """The model's own chat template applied by the server (no fallback: reuse needs the exact prompt)."""
        data = self._post(self.root + "/apply-template", {"messages": messages, "chat_template_kwargs": TEMPLATE_KWARGS})
        prompt = data.get("prompt")
        if not isinstance(prompt, str) or not prompt:
            raise LLMError("판정 모델 응답을 읽지 못함", "apply-template without prompt")
        return prompt

    def _tokenize(self, text: str, add_special: bool) -> list[int]:
        data = self._post(self.root + "/tokenize", {"content": text, "add_special": add_special, "parse_special": True})
        toks = data.get("tokens")
        if not isinstance(toks, list) or not all(isinstance(t, int) for t in toks):
            raise LLMError("판정 모델 응답을 읽지 못함", "tokenize without token ids")
        return toks

    def _apply_template(self, messages: list[dict[str, str]]) -> str:
        try:
            data = self._post(self.root + "/apply-template", {"messages": messages, "chat_template_kwargs": TEMPLATE_KWARGS})
            prompt = data.get("prompt")
            if isinstance(prompt, str) and prompt:
                return prompt
        except LLMOffline:
            raise
        except LLMError:
            pass
        # fallback: ChatML, the template of the measured model family
        parts = [f"<|im_start|>{m['role']}\n{m['content']}<|im_end|>\n" for m in messages]
        return "".join(parts) + "<|im_start|>assistant\n"

    # ---- free text (benchmark only) ---------------------------------------
    def generate(self, messages: list[dict[str, str]], max_tokens: int = 128) -> tuple[str, dict[str, Any], float]:
        """Free generation; returns (text, server timings, latency ms). Used by tools/bench_llm.py."""
        with self._lock:
            self._head = None
            t0 = time.perf_counter()
            data = self._post(self.base_url + "/chat/completions", {
                "model": self.model, "messages": messages, "max_tokens": max_tokens, "temperature": 0.0,
                "cache_prompt": False,
            })
        text, _ = _entries_from_chat(data)
        return text, data.get("timings") or {}, (time.perf_counter() - t0) * 1000


def _choice(text: str, entries: list[dict[str, Any]], letters: list[str], top_n: int, latency: float,
            timings: dict[str, Any], endpoint: str) -> ChoiceResult:
    probs, mass = renormalise(entries, letters)
    letter = max(letters, key=lambda x: probs[x]) if mass > 0 else None
    return ChoiceResult(letter=letter, probs=probs, raw_text=text, mass=mass, latency_ms=latency,
                        timings=timings, endpoint=endpoint, slack=unseen_slack(entries, letters, letter, top_n))


# Endpoint missing on this server (not llama-server, or too old): reuse is switched off for good.
_MISSING_ENDPOINT = (404, 405, 501)


# ---- module-level client ------------------------------------------------------

_override: LLMClient | None = None
_cache: dict[tuple[str, str, str], LLMClient] = {}
_cache_lock = threading.Lock()
_own_server: Callable[[], bool] | None = None


def set_own_server_check(check: Callable[[], bool] | None) -> None:
    """model_server installs `lambda: manager.managed`: the app's client reuses the prompt cache only on a
    server this program started itself (with --cache-ram 0), never on someone else's server on the port."""
    global _own_server
    _own_server = check
    with _cache_lock:
        for c in _cache.values():
            c.own_server = check


def get_client() -> LLMClient:
    """Client for the configured model server. Raises NonLoopbackURL for a non-loopback URL."""
    if _override is not None:
        return _override
    s = get_settings()
    key = (s.llm_base_url, s.llm_model, DEFAULT_API)
    with _cache_lock:  # one client (and one lock) per server, also when two threads ask at once
        c = _cache.get(key)
        if c is None:
            c = _cache[key] = LLMClient(s.llm_base_url, model=s.llm_model)
            c.own_server = _own_server
    return c


@contextmanager
def use_client(client: LLMClient) -> Iterator[LLMClient]:
    """Temporarily route every model call to `client` (tests, benchmark)."""
    global _override
    prev = _override
    _override = client
    try:
        yield client
    finally:
        _override = prev
