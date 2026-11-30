"""S1: evidence index channels, RRF fusion and the pluggable semantic channel."""

from __future__ import annotations

import pytest

from docassist import index, store


def test_word_tokens_add_hangul_bigrams():
    toks = index.word_tokens("참가인원은 120명")
    assert {"참가인원은", "참가", "인원", "120", "명"} <= set(toks)


def test_rrf_rewards_agreement():
    scores = index.rrf([[1, 2, 3], [3, 2], [2]])
    assert max(scores, key=scores.get) == 2
    assert scores[2] == pytest.approx(1 / 62 + 1 / 62 + 1 / 61)


@pytest.fixture()
def tiny_case(home):
    cid = store.create_case("2026-9999", "가상", "test")
    d1 = store.add_document(cid, filename="계획서.hwpx", doc_type="plan", parse_ok=1, version=1)
    d2 = store.add_document(cid, filename="배치표.pdf", doc_type="staffing", parse_ok=1, version=1)
    store.replace_blocks(d1, [
        {"page": 1, "seq": 1, "kind": "paragraph", "text": "□ 참가 인원: 120명"},
        {"page": 2, "seq": 1, "kind": "paragraph", "text": "응급 조치 담당자 지정"},
    ])
    store.replace_blocks(d2, [{"page": 1, "seq": 1, "kind": "paragraph", "text": "참가인원 100명 기준"}])
    index.index_case(cid)
    yield cid
    index.set_embedder(None)


def test_two_syllable_words_and_spacing_variants(tiny_case):
    hits = index.search(tiny_case, "참가 인원", 5)
    assert {h.filename for h in hits[:2]} == {"계획서.hwpx", "배치표.pdf"}
    assert all(h.block_id and h.page == 1 for h in hits[:2])
    # page accuracy: the block on page 2 is reported on page 2
    hit = index.search(tiny_case, "응급 조치", 1)[0]
    assert hit.page == 2 and "응급 조치" in hit.snippet
    assert index.search(tiny_case, 120, 3)[0].filename == "계획서.hwpx"  # non-str queries are accepted
    assert index.search(tiny_case, "   ", 3) == []


def test_superseded_documents_are_not_searched(tiny_case):
    docs = store.list_documents(tiny_case)
    staffing = next(d for d in docs if d["doc_type"] == "staffing")
    new = store.add_document(tiny_case, filename="배치표_수정.pdf", doc_type="staffing", parse_ok=1, version=2,
                             supersedes=staffing["id"])
    store.replace_blocks(new, [{"page": 1, "seq": 1, "kind": "paragraph", "text": "참가인원 120명 기준"}])
    index.index_case(tiny_case)
    names = {h.filename for h in index.search(tiny_case, "참가인원", 5)}
    assert "배치표.pdf" not in names and "배치표_수정.pdf" in names


class FakeEmbedder:
    """Maps a few concepts to fixed vectors; stands in for a local embedding model."""

    name = "fake-1"

    def embed(self, texts):
        def vec(t):
            return [1.0 if ("응급" in t or "구급" in t) else 0.0, 1.0 if "인원" in t else 0.0, 0.1]
        return [vec(t) for t in texts]


def test_semantic_channel_is_off_by_default_and_pluggable(tiny_case):
    assert index.channels() == ["trigram", "words"]
    assert index.search(tiny_case, "구급", 3) == []
    index.set_embedder(FakeEmbedder())
    index.index_case(tiny_case)
    assert "semantic" in index.channels()
    hit = index.search(tiny_case, "구급", 1)[0]       # no lexical overlap with «응급 조치»
    assert hit.page == 2 and "응급" in hit.snippet
    assert index.stats(tiny_case)["vectors"] == 3
