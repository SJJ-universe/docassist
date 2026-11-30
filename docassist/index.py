"""Evidence index and search over masked blocks (근거 색인·검색).

Owner: stream S1. Keeps the foundation signatures `index_case(case_id)` and
`search(case_id, query, k)`. Channels, fused with Reciprocal Rank Fusion (RRF, k=60):
  1. trigram  - SQLite FTS5 trigram tokenizer: exact substrings and phrases (>= 3 chars)
  2. words    - SQLite FTS5 over word + Hangul character-bigram tokens, so two-syllable
                words («참가», «인원») and spacing variants («참가인원») still match
  3. semantic - optional local embedding model behind the `Embedder` interface. Disabled
                unless one is configured (`set_embedder` or DOCASSIST_EMBEDDER=module:factory).
                Nothing is downloaded; no network.
Every hit is a block, so results carry doc id, file name, page and block id and the UI
can open the page and highlight the exact block.
"""

from __future__ import annotations

import importlib
import json
import math
import os
import re
from typing import Any, Protocol

from . import store
from .models import Evidence

RRF_K = 60
CHANNEL_DEPTH = 50   # hits taken from each channel before fusion

INDEX_SQL = """
CREATE VIRTUAL TABLE IF NOT EXISTS fts_blocks USING fts5(
    text, case_id UNINDEXED, doc_id UNINDEXED, block_id UNINDEXED, tokenize='trigram'
);
CREATE VIRTUAL TABLE IF NOT EXISTS fts_words USING fts5(
    tokens, case_id UNINDEXED, doc_id UNINDEXED, block_id UNINDEXED, tokenize='unicode61 remove_diacritics 0'
);
CREATE TABLE IF NOT EXISTS block_vectors (
    block_id INTEGER PRIMARY KEY, case_id TEXT, model TEXT, vec_json TEXT
);
CREATE INDEX IF NOT EXISTS ix_block_vectors_case ON block_vectors(case_id);
"""
store.register_schema(INDEX_SQL)


# ---- semantic channel (pluggable, off by default) ---------------------------------

class Embedder(Protocol):
    """A local embedding model. `name` identifies stored vectors; `embed` must not use the network."""

    name: str

    def embed(self, texts: list[str]) -> list[list[float]]: ...


_embedder: Embedder | None = None
_embedder_loaded = False


def set_embedder(embedder: Embedder | None) -> None:
    """Enable (or with None disable) the semantic channel. Re-index cases afterwards."""
    global _embedder, _embedder_loaded
    _embedder = embedder
    _embedder_loaded = True


def get_embedder() -> Embedder | None:
    """The configured embedder. DOCASSIST_EMBEDDER='package.module:factory' loads a local one."""
    global _embedder, _embedder_loaded
    if not _embedder_loaded:
        _embedder_loaded = True
        spec = os.environ.get("DOCASSIST_EMBEDDER", "").strip()
        if spec and ":" in spec:
            mod, _, attr = spec.partition(":")
            try:
                _embedder = getattr(importlib.import_module(mod), attr)()
            except Exception:  # noqa: BLE001 - a broken optional channel must not stop search
                _embedder = None
    return _embedder


def channels() -> list[str]:
    return ["trigram", "words"] + (["semantic"] if get_embedder() else [])


# ---- tokens -----------------------------------------------------------------------

_WORD_RE = re.compile(r"[가-힣]+|[A-Za-z]+|\d+")


def word_tokens(text: str) -> list[str]:
    """Words plus Hangul character bigrams («참가인원은» -> 참가인원은, 참가, 가인, 인원, 원은)."""
    out: list[str] = []
    for w in _WORD_RE.findall((text or "").lower()):
        out.append(w)
        if len(w) >= 3 and "가" <= w[0] <= "힣":
            out.extend(w[i:i + 2] for i in range(len(w) - 1))
    return out


def _quote(t: str) -> str:
    return '"' + t.replace('"', '""') + '"'


def _ensure(c: Any) -> None:
    c.executescript(INDEX_SQL)


# ---- build ------------------------------------------------------------------------

def index_case(case_id: str) -> int:
    """(Re)build the index for one case from its current blocks. Returns block count."""
    blocks = store.case_blocks(case_id)
    with store.connect() as c:
        _ensure(c)
        c.execute("DELETE FROM fts_blocks WHERE case_id=?", (case_id,))
        c.execute("DELETE FROM fts_words WHERE case_id=?", (case_id,))
        c.execute("DELETE FROM block_vectors WHERE case_id=?", (case_id,))
        c.executemany(
            "INSERT INTO fts_blocks(text, case_id, doc_id, block_id) VALUES (?,?,?,?)",
            [(b["text"], case_id, b["doc_id"], b["id"]) for b in blocks],
        )
        c.executemany(
            "INSERT INTO fts_words(tokens, case_id, doc_id, block_id) VALUES (?,?,?,?)",
            [(" ".join(word_tokens(b["text"])), case_id, b["doc_id"], b["id"]) for b in blocks],
        )
    emb = get_embedder()
    if emb is not None and blocks:
        try:
            vecs = emb.embed([b["text"] for b in blocks])
            with store.connect() as c:
                c.executemany(
                    "INSERT OR REPLACE INTO block_vectors(block_id, case_id, model, vec_json) VALUES (?,?,?,?)",
                    [(b["id"], case_id, emb.name, json.dumps(v)) for b, v in zip(blocks, vecs)],
                )
        except Exception:  # noqa: BLE001 - lexical search keeps working without vectors
            pass
    return len(blocks)


# ---- channels -------------------------------------------------------------------

def _terms(q: str) -> list[str]:
    return [t for t in re.split(r"\s+", q.strip()) if t]


def _trigram_hits(c: Any, case_id: str, q: str) -> list[int]:
    parts = []
    phrase = q.strip()
    if len(phrase) >= 3:
        parts.append(_quote(phrase))
    parts += [_quote(t) for t in _terms(q) if len(t) >= 3 and t != phrase]
    if not parts:
        return []
    try:
        return [int(r["block_id"]) for r in c.execute(
            "SELECT block_id, bm25(fts_blocks) AS s FROM fts_blocks WHERE fts_blocks MATCH ? AND case_id=?"
            " ORDER BY s LIMIT ?", (" OR ".join(parts), case_id, CHANNEL_DEPTH))]
    except Exception:  # noqa: BLE001 - malformed query text: this channel simply has no hits
        return []


def _word_hits(c: Any, case_id: str, q: str) -> list[int]:
    toks = list(dict.fromkeys(word_tokens(q)))
    if not toks:
        return []
    try:
        return [int(r["block_id"]) for r in c.execute(
            "SELECT block_id, bm25(fts_words) AS s FROM fts_words WHERE fts_words MATCH ? AND case_id=?"
            " ORDER BY s LIMIT ?", (" OR ".join(_quote(t) for t in toks), case_id, CHANNEL_DEPTH))]
    except Exception:  # noqa: BLE001
        return []


def _cos(a: list[float], b: list[float]) -> float:
    na = math.sqrt(sum(x * x for x in a)) or 1.0
    nb = math.sqrt(sum(x * x for x in b)) or 1.0
    return sum(x * y for x, y in zip(a, b)) / (na * nb)


def _semantic_hits(c: Any, case_id: str, q: str) -> list[int]:
    emb = get_embedder()
    if emb is None:
        return []
    try:
        qv = emb.embed([q])[0]
    except Exception:  # noqa: BLE001
        return []
    rows = c.execute("SELECT block_id, vec_json FROM block_vectors WHERE case_id=? AND model=?",
                     (case_id, emb.name)).fetchall()
    scored = sorted(((_cos(qv, json.loads(r["vec_json"])), int(r["block_id"])) for r in rows), reverse=True)
    return [bid for s, bid in scored[:CHANNEL_DEPTH] if s > 0]


def rrf(rankings: list[list[int]], k: int = RRF_K) -> dict[int, float]:
    scores: dict[int, float] = {}
    for ranking in rankings:
        for rank, bid in enumerate(ranking, start=1):
            scores[bid] = scores.get(bid, 0.0) + 1.0 / (k + rank)
    return scores


# ---- snippets ---------------------------------------------------------------------

def _snippet(text: str, q: str, width: int = 90) -> str:
    """The line (table row) that best matches the query, trimmed around the first hit."""
    terms = _terms(q)
    lines = [ln for ln in (text or "").split("\n") if ln.strip()] or [text or ""]

    flat = re.sub(r"\s+", "", q)

    def hits(ln: str) -> int:
        phrase = 1000 if flat and flat in re.sub(r"\s+", "", ln) else 0
        n = sum(1 for t in terms if t in ln)
        return phrase + n * 10 + sum(1 for t in word_tokens(q) if t in ln)

    line = max(lines, key=hits)
    pos = min([i for i in (line.find(t) for t in terms) if i >= 0] or [0])
    start = max(0, pos - width // 3) if len(line) > width else 0
    s = line[start:start + width]
    return ("…" if start > 0 else "") + s + ("…" if start + width < len(line) else "")


# ---- search -------------------------------------------------------------------------

def search(case_id: str, query: Any, k: int = 5) -> list[Evidence]:
    """Top-k evidence blocks for a query across the case's current documents."""
    query = str(query if query is not None else "").strip()
    if not query:
        return []
    blocks = {b["id"]: b for b in store.case_blocks(case_id)}
    if not blocks:
        return []
    with store.connect() as c:
        _ensure(c)
        rankings = [_trigram_hits(c, case_id, query), _word_hits(c, case_id, query),
                    _semantic_hits(c, case_id, query)]
    # exact phrase (spaces ignored) is the strongest signal: give it its own ranking
    flat = re.sub(r"\s+", "", query)
    exact = [bid for bid, b in blocks.items() if flat and flat in re.sub(r"\s+", "", b["text"] or "")]
    rankings.append(exact)
    fused = rrf([[bid for bid in r if bid in blocks] for r in rankings])
    ranked = sorted(fused.items(), key=lambda kv: (-kv[1], kv[0]))[: max(1, int(k))]
    out = []
    for bid, score in ranked:
        b = blocks[bid]
        # a block read by OCR, or a mostly typed block holding text read by OCR (its OCR spans)
        out.append(Evidence(doc_id=b["doc_id"], filename=b["filename"], page=b["page"] or 1,
                            snippet=_snippet(b["text"], query), block_id=bid, doc_type=b["doc_type"],
                            score=round(score, 5), ocr=b.get("styled") in (0, False) or bool(b.get("ocr_spans"))))
    return out


def stats(case_id: str) -> dict[str, Any]:
    """Counts shown in the UI (색인 문장 수 per channel)."""
    with store.connect() as c:
        _ensure(c)
        n = c.execute("SELECT COUNT(*) AS n FROM fts_blocks WHERE case_id=?", (case_id,)).fetchone()["n"]
        v = c.execute("SELECT COUNT(*) AS n FROM block_vectors WHERE case_id=?", (case_id,)).fetchone()["n"]
    return {"blocks": n, "vectors": v, "channels": channels()}
