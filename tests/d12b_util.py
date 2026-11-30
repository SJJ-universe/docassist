"""Shared helpers for the D12 review-fix tests: a criteria table in the data folder and store-level
fictional cases, so a scenario needs no document engine. Fictional data only."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

import yaml

from docassist import judge, store
from docassist.config import APP_ROOT, get_settings
from docassist.models import FieldValue

TABLE_SRC = APP_ROOT / "docassist" / "criteria" / "example_event_v0.yaml"


def use_table(keep: set[str] | None = None, rules_only: bool = False,
              edit: Callable[[dict[str, Any]], None] | None = None) -> Path:
    """Write a copy of the built-in table into <home>/criteria (the documented way to install a reviewed table)."""
    data = yaml.safe_load(TABLE_SRC.read_text(encoding="utf-8"))
    items = data["items"]
    if rules_only:
        items = [i for i in items if i.get("method") == "rule"]
    if keep:
        items = [i for i in items if i["id"] in keep]
    data["items"] = items
    if not any(i.get("type_specific") for i in items):
        data.pop("applies_to", None)  # a table without type-specific items is for every event type
    if edit:
        edit(data)
    folder = get_settings().home / "criteria"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / TABLE_SRC.name
    path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")
    judge.load_criteria.cache_clear()
    return path


def add_doc(cid: str, filename: str, doc_type: str, lines: list[str] | list[tuple[int, str, bool]],
            page_count: int = 1, file_type: str = "pdf", kind: str = "paragraph") -> str:
    """A document with one block per line. Lines are text (page 1, typed) or (page, text, typed)."""
    did = store.add_document(cid, filename=filename, doc_type=doc_type, parse_ok=1, page_count=page_count,
                             file_type=file_type)
    blocks = []
    seq: dict[int, int] = {}
    for ln in lines:
        page, text, typed = (1, ln, True) if isinstance(ln, str) else ln
        seq[page] = seq.get(page, 0) + 1
        blocks.append({"page": page, "seq": seq[page], "kind": kind, "text": text, "table": None, "bbox": None,
                       "styled": typed})
    store.replace_blocks(did, blocks)
    return did


def fv(key: str, value: str, did: str, doc_type: str, filename: str, ocr: bool = False, raw: str | None = None,
       block: int | None = None) -> dict[str, Any]:
    if block is None:
        bl = store.list_blocks(did)
        block = bl[0]["id"] if bl else None
    return FieldValue(key=key, value=value, raw=raw or value, doc_id=did, page=1, snippet=f"{key}: {raw or value}",
                      confidence=0.54 if ocr else 0.9, block_id=block, doc_type=doc_type, filename=filename,
                      ocr=ocr).to_dict()


def by_item(cid: str) -> dict[str, dict[str, Any]]:
    return {j["item_id"]: j for j in store.latest_judgments(cid)}


def codes(view: dict[str, Any] | None) -> list[str]:
    return [b["code"] for b in ((view or {}).get("confirm_gate") or {}).get("blockers", [])]


def audits(cid: str, action: str) -> list[dict[str, Any]]:
    return [a for a in store.list_audit(cid, 500) if a["action"] == action]


def insurance_case(amount: int, ocr: bool, case_no: str = "2026-9990") -> tuple[str, str]:
    """C-03 only: an insurance certificate whose per-person amount is typed or read from a scan."""
    cid = store.create_case(case_no, "가상 보험 사례", "test")
    ins = add_doc(cid, "보험증명.pdf", "insurance", [(1, "대인 배상(1인당): 금액", not ocr)])
    set_amount(cid, ins, amount, ocr)
    return cid, ins


def set_amount(cid: str, ins: str, amount: int, ocr: bool) -> None:
    store.replace_fields(cid, [fv("insurance_person_limit", str(amount), ins, "insurance", "보험증명.pdf", ocr=ocr,
                                  raw=f"{amount}원")])


def decide(cid: str, item_id: str, verdict: str, note: str = "원본 대조 확인") -> None:
    j = by_item(cid)[item_id]
    store.set_judgment_override(j["id"], {"verdict": verdict, "note": note, "machine_verdict": j["verdict"]})
