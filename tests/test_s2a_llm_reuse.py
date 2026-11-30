"""S2a: canonical shared-prefix reuse (llm.choose_letter_reusing) against a fake llama-server slot."""

from __future__ import annotations

import json
import math

import httpx
import pytest

from docassist import llm, model_judge, pipeline, store
from docassist.models import Evidence

from .test_s2a_llm import FakeLLM, chatml


class SlotFake:
    """llama-server's single slot as choose_letter_reusing sees it. Tokens are code points. With the cache the
    longest common prefix with the slot is reused and a fully cached prompt re-evaluates its last token; a
    generated token stays in the slot. `force_new` makes every request report that many new tokens at least
    (a slot someone else keeps changing)."""

    def __init__(self, force_new: int = 0) -> None:
        self.slot: list[int] = []
        self.force_new = force_new
        self.log: list[dict] = []
        self.meddle_before_answer = 0   # this many answer requests find the slot changed by someone else
        self.restore_whole_prompt = 0   # this many answer requests are served from an older full prompt (RAM)
        self.answer_status = 200        # HTTP status of the answer request (e.g. 400 for a too long prompt)
        self.hide_cache_counts = False  # a server whose timings carry no cache_n
        self.garbled_tokenize = 0       # this many /tokenize answers come back without token ids

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        body = json.loads(request.content or b"{}")
        if path.endswith("/apply-template"):
            return httpx.Response(200, json={"prompt": chatml(body["messages"])})
        if path.endswith("/tokenize"):
            if self.garbled_tokenize:
                self.garbled_tokenize -= 1
                return httpx.Response(200, json={"oops": True})
            return httpx.Response(200, json={"tokens": [ord(c) for c in body["content"]]})
        if path.endswith("/completion"):
            prompt = body["prompt"]
            assert isinstance(prompt, list), "token ids only"
            if body.get("n_predict") and self.answer_status != 200:
                return httpx.Response(self.answer_status, json={"error": {"message": "context too long"}})
            if body.get("n_predict") and self.meddle_before_answer:
                self.meddle_before_answer -= 1
                self.slot = [9, 9, 9]
            n_past = 0
            if body.get("cache_prompt"):
                while n_past < min(len(prompt), len(self.slot)) and prompt[n_past] == self.slot[n_past]:
                    n_past += 1
                if n_past == len(prompt):
                    n_past -= 1
            n_past = max(0, min(n_past, len(prompt) - self.force_new))
            if body.get("n_predict") and self.restore_whole_prompt:
                self.restore_whole_prompt -= 1
                n_past = len(prompt) - 1
            self.slot = list(prompt) + ([ord("A")] if body.get("n_predict") else [])
            self.log.append({"len": len(prompt), "new": len(prompt) - n_past, "cached": n_past,
                             "cache": bool(body.get("cache_prompt")), "n_predict": body.get("n_predict")})
            timings = {"prompt_n": len(prompt) - n_past, "cache_n": n_past}
            if self.hide_cache_counts:
                timings = {"prompt_n": len(prompt) - n_past}
            if not body.get("n_predict"):
                return httpx.Response(200, json={"content": "", "timings": timings})
            tops = [{"token": "A", "logprob": math.log(0.9)}, {"token": "B", "logprob": math.log(0.1)}]
            first = {"token": "A", "logprob": math.log(0.9), "top_logprobs": tops}
            return httpx.Response(200, json={"content": "A", "completion_probabilities": [first], "timings": timings})
        if path.endswith("/chat/completions"):  # a plain call replaces the slot
            self.slot = [1, 2, 3]
            self.log.append({"chat": True})
            first = {"token": "A", "logprob": math.log(0.9), "top_logprobs": [{"token": "A", "logprob": math.log(0.9)}]}
            return httpx.Response(200, json={"choices": [{"message": {"content": "A"}, "logprobs": {"content": [first]}}]})
        return httpx.Response(404, json={"error": "not found"})

    def client(self) -> llm.LLMClient:
        return llm.LLMClient("http://127.0.0.1:8081/v1", transport=httpx.MockTransport(self.handler))


SHARED = "[선택지]\nA. 충족\nB. 보완 필요\n[추출 값]\n- 참가 인원: 120\n"


def msgs(item: str) -> list[dict[str, str]]:
    return [{"role": "system", "content": "보조 판정기"},
            {"role": "user", "content": SHARED + f"[확인 항목] {item}\n[질문] 확인되는가?\n정답 글자:"}]


def head_len(messages) -> int:
    p = chatml(messages)
    return len(p[: p.index("[확인 항목]")])


def test_first_call_builds_the_head_once_and_the_next_item_only_adds_its_own_part():
    fake = SlotFake()
    c = fake.client()
    r1 = c.choose_letter_reusing(msgs("행사 목적"), ["A", "B"], "[확인 항목]")
    n = head_len(msgs("행사 목적"))
    a1, a2, b = fake.log
    assert (a1["len"], a1["cache"], a1["n_predict"]) == (n - 1, False, 0)
    assert (a2["len"], a2["new"], a2["cached"]) == (n, 1, n - 1)  # last head token alone
    assert b["cached"] == n and b["new"] == b["len"] - n  # the item's own part in one go
    assert r1.letter == "A" and r1.probs["A"] == pytest.approx(0.9) and r1.endpoint == "native-reuse"
    assert r1.timings["prefix_prompt_n"] == n

    fake.log.clear()
    c.choose_letter_reusing(msgs("안전관리 계획"), ["A", "B"], "[확인 항목]")
    a2, b = fake.log  # no A1: the slot still holds the head
    assert (a2["new"], a2["cached"]) == (1, n - 1) and b["cached"] == n


def test_a_slot_changed_by_someone_else_is_rebuilt_before_the_answer():
    fake = SlotFake()
    c = fake.client()
    c.choose_letter_reusing(msgs("행사 목적"), ["A", "B"], "[확인 항목]")
    fake.slot = [7, 7, 7]  # another program used the server in between
    fake.log.clear()
    c.choose_letter_reusing(msgs("행사 목적"), ["A", "B"], "[확인 항목]")
    n = head_len(msgs("행사 목적"))
    a2_bad, a1, a2, b = fake.log
    assert a2_bad["new"] > 1
    assert (a1["len"], a1["cache"]) == (n - 1, False) and (a2["new"], a2["cached"]) == (1, n - 1)
    assert b["cached"] == n


def test_a_plain_call_in_between_makes_the_next_reuse_start_with_a1():
    fake = SlotFake()
    c = fake.client()
    c.choose_letter_reusing(msgs("행사 목적"), ["A", "B"], "[확인 항목]")
    c.choose_letter([{"role": "user", "content": "q"}], ["A", "B"])
    fake.log.clear()
    c.choose_letter_reusing(msgs("행사 목적"), ["A", "B"], "[확인 항목]")
    assert [e.get("cache") for e in fake.log] == [False, True, True]


def test_gives_up_when_the_head_cannot_be_put_in_canonical_form():
    fake = SlotFake(force_new=2)
    with pytest.raises(llm.LLMError) as e:
        fake.client().choose_letter_reusing(msgs("행사 목적"), ["A", "B"], "[확인 항목]")
    assert e.value.reason == "판정 모델 캐시 상태를 맞추지 못함"


def test_server_without_tokenize_falls_back_to_a_plain_call_once_and_for_all():
    fake = FakeLLM()
    c = fake.client()
    r = c.choose_letter_reusing(msgs("행사 목적"), ["A", "B", "C", "D"], "[확인 항목]")
    assert r.letter == "A" and r.endpoint == "chat"
    assert fake.last("/chat/completions")["cache_prompt"] is False
    n_tok = sum(1 for p, _ in fake.requests if p.endswith("/tokenize"))
    c.choose_letter_reusing(msgs("안전관리 계획"), ["A", "B", "C", "D"], "[확인 항목]")
    assert sum(1 for p, _ in fake.requests if p.endswith("/tokenize")) == n_tok == 1


def test_prompt_without_the_split_is_a_plain_call():
    fake = SlotFake()
    r = fake.client().choose_letter_reusing([{"role": "user", "content": "질문만"}], ["A", "B"], "[확인 항목]")
    assert r.endpoint == "chat" and fake.log == [{"chat": True}]


def test_offline_server_raises_offline():
    def refuse(request):
        raise httpx.ConnectError("offline", request=request)

    c = llm.LLMClient("http://127.0.0.1:8081/v1", transport=httpx.MockTransport(refuse))
    with pytest.raises(llm.LLMOffline):
        c.choose_letter_reusing(msgs("행사 목적"), ["A", "B"], "[확인 항목]")


def test_judge_prompt_puts_the_shared_parts_first_and_others_keep_their_order():
    ev = [Evidence(doc_id="d", filename="행사계획서.hwpx", page=1, snippet="안전 요원 배치", block_id=None)]
    choices = [("A", "충족"), ("B", "보완 필요")]
    judge_user = model_judge.build_messages("확인되는가?", ev, ["- 참가 인원 (행사계획서 1쪽): 120"], choices,
                                            title="안전관리 계획", shared_first=True)[1]["content"]
    order = [judge_user.index(h) for h in ("[선택지]", "[추출 값]", model_judge.ITEM_MARK, "[질문]", "[근거 자료]")]
    assert order == sorted(order) and judge_user.count(model_judge.ITEM_MARK) == 1
    plain = model_judge.build_messages("어떤 서류인가?", ev, [], choices)[1]["content"]
    assert plain.index("[질문]") < plain.index("[선택지]") < plain.index("[근거 자료]")
    assert model_judge.ITEM_MARK not in plain


def test_the_items_of_a_case_share_one_head(home, samples):
    """Sample 0731: three model items, the head is built once (A1 once) and each item adds only its part."""
    fake = SlotFake()
    with llm.use_client(fake.client()):
        cid = pipeline.ingest([samples["case_0731"]], samples["case_0731"].name)[0]
    js = {j["item_id"]: j for j in store.latest_judgments(cid)}
    assert all(js[i]["probability"] == pytest.approx(0.9) for i in ("A-01", "C-04", "C-05"))
    assert all(js[i]["engine"] == "native-reuse" for i in ("A-01", "C-04", "C-05"))
    assert js["B-01"]["engine"] is None  # a rule item
    a1 = [e for e in fake.log if e.get("cache") is False]
    answers = [e for e in fake.log if e.get("n_predict") == 1]
    assert len(answers) == 3 and len(a1) == 1  # the three items have the same choices and extracted values
    assert len({e["cached"] for e in answers}) == 1 and answers[0]["cached"] == a1[0]["len"] + 1


@pytest.mark.parametrize("meddle", ["slot", "ram"])
def test_an_answer_computed_on_a_changed_slot_is_thrown_away_and_redone(meddle):
    """Between A2 and B another client used the server (or the server restored an older full prompt): B's own
    counts show it, the answer is discarded and A1, A2, B run again."""
    fake = SlotFake()
    if meddle == "slot":
        fake.meddle_before_answer = 1
    else:
        fake.restore_whole_prompt = 1
    r = fake.client().choose_letter_reusing(msgs("행사 목적"), ["A", "B"], "[확인 항목]")
    n = head_len(msgs("행사 목적"))
    answers = [e for e in fake.log if e.get("n_predict") == 1]
    assert len(answers) == 2 and answers[-1]["cached"] == n
    assert [e.get("cache") for e in fake.log] == [False, True, True, False, True, True]
    assert r.letter == "A" and r.endpoint == "native-reuse"


def test_answers_that_keep_coming_back_wrong_end_in_an_error():
    fake = SlotFake()
    fake.meddle_before_answer = 2
    with pytest.raises(llm.LLMError) as e:
        fake.client().choose_letter_reusing(msgs("행사 목적"), ["A", "B"], "[확인 항목]")
    assert e.value.reason == "판정 모델 캐시 상태를 맞추지 못함"


def test_a_request_error_defers_the_item_but_keeps_reuse_on():
    fake = SlotFake()
    c = fake.client()
    fake.answer_status = 400
    with pytest.raises(llm.LLMError) as e:
        c.choose_letter_reusing(msgs("행사 목적"), ["A", "B"], "[확인 항목]")
    assert e.value.status == 400
    fake.answer_status = 200
    fake.log.clear()
    r = c.choose_letter_reusing(msgs("행사 목적"), ["A", "B"], "[확인 항목]")
    assert r.endpoint == "native-reuse" and not any(e.get("chat") for e in fake.log)


def test_a_server_that_hides_its_cache_counts_gets_plain_calls():
    fake = SlotFake()
    fake.hide_cache_counts = True
    c = fake.client()
    r = c.choose_letter_reusing(msgs("행사 목적"), ["A", "B"], "[확인 항목]")
    assert r.endpoint == "chat"
    fake.log.clear()
    c.choose_letter_reusing(msgs("안전관리 계획"), ["A", "B"], "[확인 항목]")
    assert fake.log == [{"chat": True}]  # no reuse attempt any more


def test_the_apps_client_reuses_only_on_its_own_server(monkeypatch):
    """Someone else's server on the port (not started with --cache-ram 0): plain calls, without switching
    reuse off for when our own server answers again."""
    fake = SlotFake()
    c = fake.client()
    ours = {"v": False}
    c.own_server = lambda: ours["v"]
    assert c.choose_letter_reusing(msgs("행사 목적"), ["A", "B"], "[확인 항목]").endpoint == "chat"
    ours["v"] = True
    assert c.choose_letter_reusing(msgs("행사 목적"), ["A", "B"], "[확인 항목]").endpoint == "native-reuse"


def test_get_client_wires_the_own_server_check(monkeypatch, home):
    from docassist import model_server

    llm._cache.clear()
    try:
        c = llm.get_client()
        assert c.own_server is not None
        monkeypatch.setattr(model_server.manager, "proc", None)
        assert c.own_server() is False  # nothing started by this program
    finally:
        llm._cache.clear()


def test_an_unreadable_answer_fails_only_its_item_and_reuse_stays_on():
    fake = SlotFake()
    fake.garbled_tokenize = 1
    c = fake.client()
    with pytest.raises(llm.LLMError) as e:
        c.choose_letter_reusing(msgs("행사 목적"), ["A", "B"], "[확인 항목]")
    assert e.value.reason == "판정 모델 응답을 읽지 못함" and e.value.status is None
    assert c.choose_letter_reusing(msgs("행사 목적"), ["A", "B"], "[확인 항목]").endpoint == "native-reuse"


def test_a_plain_server_is_recorded_as_such_on_the_judgment(home, samples):
    with llm.use_client(FakeLLM().client()):
        cid = pipeline.ingest([samples["case_0731"]], samples["case_0731"].name)[0]
    js = {j["item_id"]: j for j in store.latest_judgments(cid)}
    assert js["A-01"]["engine"] == "chat"
