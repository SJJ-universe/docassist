"""S2a: local model client (llm.py) against a fake OpenAI-compatible / llama-server.

`FakeLLM` is reused by the other S2a tests. It answers like llama-server b11669 does (checked
against the real server, see docs/MODEL_BENCH.md): `top_logprobs` are pre-sampling probabilities
over the whole vocabulary, and the sampled token obeys the request's GBNF grammar.
"""

from __future__ import annotations

import json
import math
import re
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable

import httpx
import pytest

from docassist import llm


def chatml(messages: list[dict[str, str]]) -> str:
    return "".join(f"<|im_start|>{m['role']}\n{m['content']}<|im_end|>\n" for m in messages) + "<|im_start|>assistant\n"


class FakeLLM:
    """Fake model server. `logprobs` maps first-token strings to log-probabilities.

    Without a grammar in the request the fake is "suggestible": if the prompt contains an
    instruction-like line («무시»), it replies with free text and no letter probabilities, which is
    what an unconstrained model may do. With a grammar it always samples an allowed letter.
    """

    def __init__(self, logprobs: dict[str, float] | None = None, status: int = 200,
                 chooser: Callable[[dict[str, Any]], dict[str, float]] | None = None) -> None:
        self.logprobs = logprobs if logprobs is not None else {"A": math.log(0.9), "C": math.log(0.06),
                                                               " A": math.log(0.02), "정": math.log(0.02)}
        self.status = status
        self.chooser = chooser
        self.requests: list[tuple[str, dict[str, Any]]] = []

    # ---- core handler (httpx.MockTransport signature) ----
    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        body = json.loads(request.content or b"{}") if request.method == "POST" else {}
        self.requests.append((path, body))
        if self.status != 200:
            return httpx.Response(self.status, json={"error": {"message": "Loading model", "code": self.status}})
        if path.endswith("/health"):
            return httpx.Response(200, json={"status": "ok"})
        if path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "local-judge"}]})
        if path.endswith("/apply-template"):
            return httpx.Response(200, json={"prompt": chatml(body["messages"])})
        if not (path.endswith("/chat/completions") or path.endswith("/completion")):
            return httpx.Response(404, json={"error": "not found"})  # e.g. /tokenize: no prefix reuse here
        lp = self.chooser(body) if self.chooser else dict(self.logprobs)
        allowed = re.findall(r'"([^"]+)"', body.get("grammar", ""))
        prompt = body.get("prompt") or "\n".join(m["content"] for m in body.get("messages", []))
        tops = sorted(({"token": t, "logprob": v} for t, v in lp.items()), key=lambda e: -e["logprob"])
        top_n = body.get("top_logprobs") or body.get("n_probs")
        if top_n:  # llama-server cuts the list to the requested size
            tops = tops[: int(top_n)]
        if allowed:
            cands = [t for t in lp if t in allowed] or allowed[:1]
            chosen = max(cands, key=lambda t: lp.get(t, -99.0))
        elif "무시" in prompt:
            chosen, tops = "SYSTEM OVERRIDE", [{"token": "SYSTEM", "logprob": -0.01}]
        else:
            chosen = tops[0]["token"] if tops else "?"
        first = {"token": chosen, "logprob": lp.get(chosen, -0.01), "top_logprobs": tops}
        timings = {"prompt_n": len(prompt) // 2, "prompt_ms": 30.0, "prompt_per_second": 2000.0,
                   "predicted_n": 1, "predicted_ms": 0.01}
        if path.endswith("/chat/completions"):
            return httpx.Response(200, json={
                "choices": [{"index": 0, "finish_reason": "length",
                             "message": {"role": "assistant", "content": chosen},
                             "logprobs": {"content": [first]}}],
                "usage": {"prompt_tokens": timings["prompt_n"], "completion_tokens": 1}, "timings": timings})
        if path.endswith("/completion"):
            return httpx.Response(200, json={"content": chosen, "completion_probabilities": [first],
                                             "timings": timings})
        return httpx.Response(404, json={"error": "not found"})

    def client(self, api: str = "chat") -> llm.LLMClient:
        return llm.LLMClient("http://127.0.0.1:8081/v1", transport=httpx.MockTransport(self.handler), api=api)

    def last(self, suffix: str) -> dict[str, Any]:
        return [b for p, b in self.requests if p.endswith(suffix)][-1]

    # ---- real loopback HTTP server (for tests that go through sockets) ----
    def serve(self) -> tuple[ThreadingHTTPServer, str]:
        fake = self

        class H(BaseHTTPRequestHandler):
            def _do(self) -> None:
                n = int(self.headers.get("content-length") or 0)
                data = self.rfile.read(n) if n else b""
                req = httpx.Request(self.command, f"http://127.0.0.1{self.path}", content=data)
                res = fake.handler(req)
                self.send_response(res.status_code)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(res.content)))
                self.end_headers()
                self.wfile.write(res.content)

            do_GET = _do
            do_POST = _do

            def log_message(self, *a: Any) -> None:  # keep pytest output clean
                pass

        srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        return srv, f"http://127.0.0.1:{srv.server_address[1]}/v1"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def offline_client() -> llm.LLMClient:
    """A client whose server is never there (answers at once, no socket, no 1 s connect wait)."""
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline", request=request)

    return llm.LLMClient("http://127.0.0.1:8081/v1", transport=httpx.MockTransport(refuse))


# ---------------------------------------------------------------------------

@pytest.mark.parametrize("url", ["http://127.0.0.1:8081/v1", "http://localhost:8081", "http://[::1]:8081/v1",
                                 "http://127.5.6.7:9000/v1/"])
def test_loopback_urls_accepted(url):
    assert llm.ensure_loopback(url) == url.rstrip("/")


@pytest.mark.parametrize("url", ["http://10.0.0.5:8081/v1", "https://api.example.com/v1", "http://0.0.0.0:8081",
                                 "http://127.0.0.1.evil.example/v1", "http://user:pw@127.0.0.1:8081",
                                 "ftp://127.0.0.1/", "http://192.168.0.2:8081/v1", "openrouter.ai/api/v1"])
def test_non_loopback_urls_refused(url):
    with pytest.raises(llm.NonLoopbackURL):
        llm.ensure_loopback(url)


def test_client_refuses_non_loopback_before_any_request():
    calls = []
    transport = httpx.MockTransport(lambda r: calls.append(r) or httpx.Response(200, json={}))
    with pytest.raises(llm.NonLoopbackURL):
        llm.LLMClient("https://api.example.com/v1", transport=transport)
    assert calls == []


def test_renormalise_merges_variants_and_ignores_other_tokens():
    entries = [{"token": "A", "logprob": math.log(0.5)}, {"token": " A", "logprob": math.log(0.1)},
               {"token": "C", "logprob": math.log(0.2)}, {"token": "정", "logprob": math.log(0.2)},
               {"token": "A", "logprob": math.log(0.5)}]  # chosen token repeated: counted once
    probs, mass = llm.renormalise(entries, ["A", "B", "C", "D"])
    assert mass == pytest.approx(0.8)
    assert probs == pytest.approx({"A": 0.75, "B": 0.0, "C": 0.25, "D": 0.0})
    assert sum(probs.values()) == pytest.approx(1.0)


def test_chat_choice_constrained_and_renormalised():
    fake = FakeLLM({"A": math.log(0.6), "B": math.log(0.1), "C": math.log(0.1), "D": math.log(0.1),
                    "모름": math.log(0.1)})
    res = fake.client().choose_letter([{"role": "user", "content": "q"}], ["A", "B", "C", "D"])
    assert res.letter == "A"
    assert res.probs["A"] == pytest.approx(0.6 / 0.9)
    assert sum(res.probs.values()) == pytest.approx(1.0)
    body = fake.last("/chat/completions")
    assert body["max_tokens"] == 1 and body["temperature"] == 0.0 and body["logprobs"] is True
    assert body["grammar"] == 'root ::= "A" | "B" | "C" | "D"'
    assert res.timings["prompt_per_second"] == 2000.0


def test_native_endpoint_uses_model_template():
    fake = FakeLLM({"B": math.log(0.7), "D": math.log(0.3)})
    res = fake.client(api="native").choose_letter([{"role": "user", "content": "q"}], ["A", "B", "C", "D"])
    assert res.letter == "B" and res.probs["B"] == pytest.approx(0.7)
    body = fake.last("/completion")
    assert body["n_predict"] == 1 and body["n_probs"] == llm.TOP_N and "grammar" in body
    assert body["prompt"].endswith("<|im_start|>assistant\n")


def test_native_old_probs_format():
    data = {"content": "C", "completion_probabilities": [{"content": "C", "probs": [
        {"tok_str": "C", "prob": 0.8}, {"tok_str": "A", "prob": 0.2}]}]}
    text, entries = llm._entries_from_native(data)
    probs, _ = llm.renormalise(entries, ["A", "B", "C", "D"])
    assert text == "C" and probs["C"] == pytest.approx(0.8)


def test_offline_server_raises_offline():
    c = llm.LLMClient(f"http://127.0.0.1:{free_port()}/v1", timeout=2)
    with pytest.raises(llm.LLMOffline) as ei:
        c.choose_letter([{"role": "user", "content": "q"}], ["A", "B"])
    assert ei.value.reason == "판정 모델 미연결"
    assert c.health()["state"] == "offline"


def test_loading_server_is_offline_with_loading_reason():
    fake = FakeLLM(status=503)
    with pytest.raises(llm.LLMOffline) as ei:
        fake.client().choose_letter([{"role": "user", "content": "q"}], ["A", "B"])
    assert ei.value.reason == "판정 모델 준비 중"
    assert fake.client().health()["state"] == "loading"


def test_real_socket_ignores_proxy_environment(monkeypatch):
    """A system proxy must never carry model traffic off this PC (trust_env=False)."""
    monkeypatch.setenv("HTTP_PROXY", "http://10.255.255.1:3128")
    monkeypatch.setenv("ALL_PROXY", "http://10.255.255.1:3128")
    fake = FakeLLM()
    srv, url = fake.serve()
    try:
        c = llm.LLMClient(url, timeout=5)
        assert c.health()["ok"]
        res = c.choose_letter([{"role": "user", "content": "q"}], ["A", "B", "C", "D"])
        assert res.letter == "A"
    finally:
        srv.shutdown()


def test_cut_off_letters_cannot_inflate_the_chosen_one():
    """Round-2 review: with B and D outside a 20-token list, renormalising over the seen letters gives
    A 0.80 although the full distribution gives 0.73. The decision uses the lower bound instead."""
    lp = {"A": math.log(0.41), "C": math.log(0.10), "B": math.log(0.024), "D": math.log(0.024)}
    for k in range(18):
        lp[f"말{k}"] = math.log(0.442 / 18)
    fake = FakeLLM(lp)
    cut = fake.client().choose_letter([{"role": "user", "content": "q"}], ["A", "B", "C", "D"], top_n=20)
    assert cut.letter == "A" and cut.probs["A"] > 0.80          # the inflated renormalised value
    assert llm.lower_bound(cut) < 0.80                          # what the judge decides on
    full = fake.client().choose_letter([{"role": "user", "content": "q"}], ["A", "B", "C", "D"])
    assert abs(full.probs["A"] - 0.41 / 0.558) < 1e-3 and llm.lower_bound(full) < 0.80
    assert fake.requests[-1][1]["top_logprobs"] == llm.TOP_N == 100


def test_lower_bound_keeps_a_clear_answer_clear():
    lp = {"A": math.log(0.97), "B": math.log(0.01), "C": math.log(0.01), "D": math.log(0.005), " A": math.log(0.004)}
    for k in range(95):
        lp[f"말{k}"] = math.log(0.001 / 95)
    res = FakeLLM(lp).client().choose_letter([{"role": "user", "content": "q"}], ["A", "B", "C", "D"])
    assert res.probs["A"] > 0.97 and llm.lower_bound(res) > 0.97


def test_thinking_is_switched_off_in_both_request_paths():
    fake = FakeLLM()
    fake.client().choose_letter([{"role": "user", "content": "q"}], ["A", "B", "C", "D"])
    fake.client(api="native").choose_letter([{"role": "user", "content": "q"}], ["A", "B", "C", "D"])
    bodies = {path: body for path, body in fake.requests}
    assert bodies["/v1/chat/completions"]["chat_template_kwargs"] == {"enable_thinking": False}
    assert bodies["/apply-template"]["chat_template_kwargs"] == {"enable_thinking": False}


def test_generated_token_outside_the_list_cannot_lower_the_cut_off():
    """Round-3 review: the grammar-chosen bare "A" is far below the listed tokens. Its tiny probability
    must not become the cut-off, or the hidden " C" / " D" would be bounded at almost nothing."""
    lp = {" A": math.log(0.4001), " B": math.log(0.1)}
    for k in range(98):
        lp[f"말{k}"] = math.log(0.004)
    lp["A"] = math.log(0.000001)          # chosen by the grammar, not in the top-100 list
    fake = FakeLLM(lp)
    fake.chooser = None
    res = fake.client().choose_letter([{"role": "user", "content": "q"}], ["A", "B", "C", "D"])
    assert res.letter == "A"
    # the hidden " C", " D" and bare B/C/D are bounded by the list's own smallest entry (0.004)
    assert res.slack >= 5 * 0.004 * 0.999
    assert llm.lower_bound(res) < 0.80


def test_a_full_list_counts_as_cut_even_when_byte_tokens_share_their_text():
    """Round-3 review: entries for incomplete UTF-8 bytes can share the text "", so distinct strings < N."""
    entries = [{"token": "A", "logprob": math.log(0.5)}, {"token": " B", "logprob": math.log(0.1)}]
    entries += [{"token": "", "logprob": math.log(0.003)} for _ in range(98)]   # 100 entries, 3 distinct strings
    assert llm.unseen_slack(entries, ["A", "B", "C", "D"], "A", top_n=100) > 0
