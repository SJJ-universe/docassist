"""Shared helpers for the criteria-pack tests: a pack written straight into the data folder and store-level
fictional cases, so a check scenario needs no document engine. Fictional data only."""

from __future__ import annotations

import json
from typing import Any

import yaml

from docassist import criteria_pack, judge, store


def make_pack(items: list[dict[str, Any]], doc_names: dict[str, Any] | None = None, title: str = "가상 시험 기준",
              apply: bool = True, **table: Any) -> str:
    """A criteria pack with these items (reviewed unless they say otherwise), applied by default."""
    pid = store.new_id("pk_")
    d = criteria_pack.packs_dir() / pid
    (d / "sources").mkdir(parents=True)
    data = {"id": f"pack_{pid}", "version": "test", "title": title, "pack_id": pid, "required_docs": [],
            **({"doc_names": doc_names} if doc_names else {}), **table,
            "items": [{"area": "시험", "basis": "가상 기준", "enabled": True, "reviewed": True, **it} for it in items]}
    (d / "table.yaml").write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")
    (d / "pack.json").write_text(json.dumps({"id": pid, "title": title, "created_at": store.now(),
                                             "updated_at": store.now(), "sources": [], "applied_at": None,
                                             "problems": []}, ensure_ascii=False), encoding="utf-8")
    judge.load_criteria.cache_clear()
    if apply:
        criteria_pack.apply(pid)
    return pid


def check(item_id: str, kind: str, params: dict[str, Any], title: str = "", **extra: Any) -> dict[str, Any]:
    return {"id": item_id, "title": title or f"{kind} 시험", "method": "check", "check": kind, "params": params,
            **extra}


def doc(cid: str, filename: str, doc_type: str, lines: list[Any], page_count: int = 1, parse_ok: int = 1,
        parts: list[dict[str, Any]] | None = None) -> str:
    """A document whose blocks are given as text (page 1, typed), (page, text, typed) or {"table": rows, ...}."""
    did = store.add_document(cid, filename=filename, doc_type=doc_type, parse_ok=parse_ok, page_count=page_count,
                             file_type=filename.rsplit(".", 1)[-1], parse_rev=7, unread_json='{"doc": [], "pages": {}}',
                             parts_json=json.dumps(parts, ensure_ascii=False) if parts else None)
    blocks = []
    seq: dict[int, int] = {}
    for ln in lines:
        if isinstance(ln, dict):
            page, typed, rows = ln.get("page", 1), ln.get("typed", True), ln["table"]
            text, table, kind = "\n".join(" | ".join(r) for r in rows), rows, "table"
        else:
            page, text, typed = (1, ln, True) if isinstance(ln, str) else ln
            table, kind = None, "paragraph"
        seq[page] = seq.get(page, 0) + 1
        blocks.append({"page": page, "seq": seq[page], "kind": kind, "text": text, "table": table, "bbox": None,
                       "styled": typed})
    store.replace_blocks(did, blocks)
    return did


def by_item(cid: str) -> dict[str, dict[str, Any]]:
    return {j["item_id"]: j for j in store.latest_judgments(cid)}


def judged(cid: str) -> dict[str, dict[str, Any]]:
    judge.run_case(cid, background=False)
    return by_item(cid)
