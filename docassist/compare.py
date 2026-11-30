"""Supplement re-review (보완자료 전후 비교).

Owner: stream S2a. Flow for `run_supplement(case_id, files)`, one case operation from start to end
(store.case_operation: another window's «다시 판정» or document type change waits, its override is refused, and
its confirm gate says «busy»):
  0. background work on the case stops first (model_queue.cancel), before anything changes; then the case's
     input revision is bumped: from now on its previous judgment run no longer confirms an opinion (another
     window cannot confirm while the documents are read and judged again) and no model result for it is
     published; the current judgments and missing documents are remembered (before)
  1. pipeline.add_supplement -> new documents (version 2) supersede the latest one of the same type
  2. kordoc compare for every superseded pair -> changed blocks (text masked before it is kept)
  3. (a failure up to here gives the old run's job back: model_queue.resume; as the revision already moved, the job
     closes the old run's pending items as 판단 유보 «보완자료 반영이 실패해 …», model_queue.note_failure)
  4. pipeline.refresh_case -> missing docs, extraction, index, judgments again (after); synchronous even
     in background mode, so the model items are decided before the diff (a failing re-run does the same)
  5. before/after diff per item: resolved / still open / new, and missing documents resolved; an item whose
     reviewer decision was dropped (the reading behind it changed, judge.carry_plan) or that still waits for a
     new decision (`reask`) is listed as still open «담당자 판단 다시 필요», whatever its new verdict
  6. redraft the opinion (kind «redraft») with «[보완 확인]» notes for what was resolved; the reviewer's own
     notes are carried by opinion.draft (they then need the reviewer's re-acknowledgement before confirming)
The whole result is stored in `supplement_reviews` and audited.
"""

from __future__ import annotations

import json
import subprocess
import zipfile
from pathlib import Path
from typing import Any

from . import kordoc_bridge, model_queue, opinion, pii, pipeline, store
from .models import DOC_TYPE_LABELS, VERDICT_LABELS, DocType, Verdict

store.register_schema(
    """
    CREATE TABLE IF NOT EXISTS supplement_reviews (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        case_id TEXT,
        created_at REAL,
        actor TEXT,
        source TEXT,
        result_json TEXT
    );
    """
)

MAX_CHANGES = 8
MAX_TEXT = 160


def _label(v: str | None) -> str:
    if not v:
        return "없음"
    try:
        return VERDICT_LABELS[Verdict(v)]
    except ValueError:
        return v


PENDING = "pending"   # «before» of an item the background judge had not decided yet (no verdict)
REDECIDE_NOTE = "담당자 판단 다시 필요"   # a dropped (or still unanswered) reviewer decision, whatever the verdicts


def _effective(j: dict[str, Any]) -> str:
    ov = (j.get("override") or {}).get("verdict")
    if j.get("pending") and not ov:
        return PENDING
    return ov or j["verdict"]


def _entry(item_id: str, b: dict[str, Any] | None, a: dict[str, Any] | None) -> dict[str, Any]:
    bv = _effective(b) if b else None
    av = _effective(a) if a else None
    ref = a or b or {}
    # the reviewer had decided the item and the re-run dropped that decision (its reading changed)
    dropped = bool(b and (b.get("override") or {}).get("verdict") and a and not (a.get("override") or {}).get("verdict"))
    reask = bool(a and a.get("reask") and not (a.get("override") or {}).get("verdict"))
    reading = bool(b and a and not b.get("pending") and not a.get("pending")
                   and ((b.get("reason") or "") != (a.get("reason") or "") or b.get("guard") != a.get("guard")))
    return {
        "item_id": item_id, "title": ref.get("title", ""), "area": ref.get("area", ""),
        "before": bv, "after": av,
        "before_label": "판정 중" if bv == PENDING else _label(bv), "after_label": _label(av),
        "before_reason": (b or {}).get("reason", ""), "after_reason": (a or {}).get("reason", ""),
        "after_probability": (a or {}).get("probability"),
        "evidence": (a or {}).get("evidence") or [],
        "override_dropped": dropped,
        "reask": reask,
        "note": REDECIDE_NOTE if dropped or reask else "",
        "changed": bv != av or dropped or reading,
    }


def judgment_diff(before: list[dict[str, Any]], after: list[dict[str, Any]]) -> dict[str, Any]:
    """Classify each check item by its effective verdict before and after the supplement.

    An item the background judge had not decided before (placeholder, «before» = PENDING) has no verdict to
    compare: met after counts as met, otherwise it is still open (never «resolved» nor «new»). An item whose
    reviewer decision the re-run dropped, or that still waits for a new decision (`reask`), is still open «담당자
    판단 다시 필요» whatever its verdicts: the reviewer decides it again (the gate's «redecide» or «undecided»),
    so the supplement result never calls it resolved or met."""
    met = Verdict.MET.value
    bmap = {j["item_id"]: j for j in before}
    amap = {j["item_id"]: j for j in after}
    order = [j["item_id"] for j in after] + [i for i in bmap if i not in amap]
    out: dict[str, Any] = {"resolved": [], "still_open": [], "new": [], "met": 0}
    for item_id in order:
        b, a = bmap.get(item_id), amap.get(item_id)
        if a is None:
            continue
        bv, av = (_effective(b) if b else None), _effective(a)
        e = _entry(item_id, b, a)
        if e["override_dropped"] or e["reask"]:
            e["changed"] = True
            out["still_open"].append(e)
        elif bv == PENDING:
            if av == met:
                out["met"] += 1
            else:
                e["changed"] = True
                out["still_open"].append(e)
        elif bv not in (None, met) and av == met:
            out["resolved"].append(e)
        elif bv not in (None, met) and av != met:
            out["still_open"].append(e)
        elif av != met:
            out["new"].append(e)
        else:
            out["met"] += 1
    return out


def missing_diff(before: list[dict[str, Any]], after: list[dict[str, Any]],
                 new_docs: list[dict[str, Any]]) -> dict[str, Any]:
    bset = [m["doc_type"] for m in before]
    aset = {m["doc_type"] for m in after}
    labels = {m["doc_type"]: m.get("label") for m in [*before, *after]}

    def label(dt: str) -> str:
        # a paper a criteria pack names is no built-in type: its label comes with the missing entry
        if dt in {d.value for d in DocType}:
            return labels.get(dt) or DOC_TYPE_LABELS[DocType(dt)]
        return labels.get(dt) or dt

    resolved = []
    for dt in bset:
        if dt not in aset:
            docs = [{"id": d["id"], "filename": d["filename"]} for d in new_docs if d["doc_type"] == dt]
            resolved.append({"doc_type": dt, "label": DOC_TYPE_LABELS[DocType(dt)] if dt in {d.value for d in DocType}
                             else label(dt), "documents": docs})
    still = [{"doc_type": m["doc_type"], "label": label(m["doc_type"])} for m in after if m["doc_type"] in set(bset)]
    new = [{"doc_type": m["doc_type"], "label": label(m["doc_type"])} for m in after if m["doc_type"] not in set(bset)]
    return {"resolved": resolved, "still_missing": still, "new": new}


def _block_text(b: dict[str, Any] | None) -> str:
    """Masked one-line text of a kordoc block (compare reads the original files, so mask first)."""
    if not b:
        return ""
    if b.get("type") == "table" and b.get("table"):
        cells = b["table"].get("cells") or []
        text = " / ".join(" | ".join((c or {}).get("text", "") for c in row) for row in cells)
    elif b.get("items"):
        text = " / ".join(i.get("text", "") if isinstance(i, dict) else str(i) for i in b["items"])
    else:
        text = b.get("text") or ""
    masked, _ = pii.mask(" ".join(text.split()))
    return masked


def focus(a: str, b: str, context: int = 16) -> tuple[str, str]:
    """Cut two versions of a block down to the part that changed, with a little context."""
    p = 0
    while p < min(len(a), len(b)) and a[p] == b[p]:
        p += 1
    s = 0
    while s < min(len(a), len(b)) - p and a[len(a) - 1 - s] == b[len(b) - 1 - s]:
        s += 1
    start = max(0, p - context)
    ref = a if len(a) >= len(b) else b
    while 0 < start and ref[start - 1] != " " and p - start < context + 12:  # start at a word boundary
        start -= 1

    def cut(t: str) -> str:
        end = min(len(t), len(t) - s + context)
        while end < len(t) and t[end] != " " and end - (len(t) - s) < context + 12:
            end += 1
        out = t[start:end]
        if len(out) > MAX_TEXT:
            out = out[:MAX_TEXT] + "…"
        return ("…" if start > 0 else "") + out + ("…" if end < len(t) and not out.endswith("…") else "")

    return cut(a), cut(b)


def pair_diff(old: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
    """kordoc block diff between a superseded document and its replacement (masked snippets)."""
    out: dict[str, Any] = {
        "doc_type": new["doc_type"], "doc_type_label": DOC_TYPE_LABELS[DocType(new["doc_type"] or "other")],
        "old": {"id": old["id"], "filename": old["filename"]}, "new": {"id": new["id"], "filename": new["filename"]},
        "stats": {}, "changes": [], "error": None,
    }
    try:
        res = kordoc_bridge.compare(old["stored_path"], new["stored_path"])
    except (RuntimeError, OSError, subprocess.TimeoutExpired, kordoc_bridge.KordocUnavailable):
        out["error"] = "두 문서를 비교하지 못했습니다. 판정 결과로 차이를 확인하세요."
        return out
    out["stats"] = res.get("stats") or {}
    for d in res.get("diffs") or []:
        if d.get("type") == "unchanged":
            continue
        b, a = d.get("before"), d.get("after")
        before, after = focus(_block_text(b), _block_text(a))
        out["changes"].append({
            "type": d.get("type"),
            "page_before": (b or {}).get("pageNumber"), "page_after": (a or {}).get("pageNumber"),
            "before": before, "after": after,
        })
        if len(out["changes"]) >= MAX_CHANGES:
            break
    return out


def _doc_brief(d: dict[str, Any]) -> dict[str, Any]:
    dt = DocType(d["doc_type"] or "other")
    return {"id": d["id"], "filename": d["filename"], "doc_type": dt.value, "doc_type_label": DOC_TYPE_LABELS[dt],
            "supersedes": d["supersedes"]}


def run_supplement(case_id: str, paths: list[str | Path], source_name: str, actor: str = "reviewer") -> dict[str, Any]:
    case = store.get_case(case_id)
    if case is None:
        raise opinion.OpinionError("건을 찾지 못했습니다. 목록을 새로 고치세요.", 404)
    _same_criteria(case_id)
    # one case operation from start to end: a «다시 판정» or a document type change of this case waits, an
    # override is refused and the confirm gate says «busy» until the supplement is reviewed
    with store.case_operation(case_id, "supplement"):
        return _run_supplement(case_id, paths, source_name, actor)


CRITERIA_CHANGED_MSG = "이 건을 판정한 뒤 검토 기준이 바뀌었습니다. 먼저 «다시 판정»을 누른 뒤 보완자료를 넣으세요."


def _same_criteria(case_id: str) -> None:
    """A supplement is compared with the run before it item by item. When the case was last judged with another
    criteria pack's table (or a pack was applied since), the items of the same id are other standards and the
    missing-paper lists belong to two tables: «보완자료로 해소» and «빠진 서류 제출됨» would be said of things the
    supplement never touched. Refused with the next step; nothing is changed."""
    from . import criteria_pack, judge

    rid = store.latest_run_id(case_id)
    run = store.get_run(rid) if rid else None
    fp = (run or {}).get("criteria_fp")
    if not fp or not (criteria_pack.active_id() or str(fp).startswith("pack_")):
        return  # no pack on either side: as before
    try:
        now = judge.criteria_fingerprint()
    except judge.CriteriaError:
        return  # the re-judgment itself says what is wrong with the table
    if now != fp:
        raise opinion.OpinionError(CRITERIA_CHANGED_MSG, 409, "outdated")


def _run_supplement(case_id: str, paths: list[str | Path], source_name: str, actor: str) -> dict[str, Any]:
    # the old run's background work stops before anything changes: no model result for the documents
    # being replaced is published meanwhile (model_queue also checks the input revision before each write)
    model_queue.cancel(case_id)
    try:
        store.bump_input_rev(case_id)  # before any document changes: the old run no longer confirms an opinion
        # «before» is the old run as the reviewer last saw it (placeholders included: judgment_diff handles them)
        before_js = store.latest_judgments(case_id)
        before_missing = (store.get_case(case_id) or {}).get("meta", {}).get("missing_docs", [])
        try:
            new_ids = pipeline.add_supplement(case_id, paths, source_name)
        except (zipfile.BadZipFile, OSError) as e:
            store.audit("supplement.failed", case_id, case_id, actor="system", source=source_name,
                        kind=type(e).__name__)
            raise opinion.OpinionError("보완자료 파일을 열지 못했습니다. 압축 파일이 손상되지 않았는지 확인하고 다시 넣으세요.") from e
        if not new_ids:
            if any(Path(p).suffix.lower() == ".zip" for p in paths):
                # classify.unpack records unreadable archives as notes instead of raising
                raise opinion.OpinionError("보완자료 파일을 열지 못했습니다. 압축 파일이 손상되지 않았는지 확인하고 다시 넣으세요.")
            raise opinion.OpinionError("보완자료에서 읽을 수 있는 파일을 찾지 못했습니다. zip·HWP·HWPX·PDF 파일을 넣으세요.")
        new_docs = [store.get_document(i) for i in new_ids]
        pairs = []
        for d in new_docs:
            if d["supersedes"]:
                old = store.get_document(d["supersedes"])
                if old:
                    pairs.append(pair_diff(old, d))
    except Exception:
        # nothing re-judged: the old run's job comes back, and since the revision moved it closes its pending rows as
        # 판단 유보 «보완자료 반영이 실패해 …» (model_queue.note_failure), never «documents changed while judging»
        model_queue.note_failure(case_id, "supplement")
        model_queue.resume(case_id)
        raise
    pipeline.refresh_case(case_id, background=False)  # the before/after diff needs every item decided
    after_js = store.latest_judgments(case_id)
    after_missing = (store.get_case(case_id) or {}).get("meta", {}).get("missing_docs", [])
    diff = judgment_diff(before_js, after_js)
    mdiff = missing_diff(before_missing, after_missing, new_docs)

    extra = opinion.resolved_items(case_id, diff["resolved"], mdiff["resolved"])
    # opinion.draft keeps the reviewer's own notes and earlier still-valid «[보완 확인]» items; edited wording of
    # generated items stays in the history
    op = opinion.draft(case_id, actor="system", kind="redraft", extra=extra, note=f"보완자료 {source_name}")

    result = {
        "case_id": case_id, "source": source_name, "created_at": store.now(),
        "documents": [_doc_brief(d) for d in new_docs],
        "pairs": pairs,
        "judgments": diff,
        "missing": mdiff,
        "counts": {"resolved": len(diff["resolved"]), "still_open": len(diff["still_open"]), "new": len(diff["new"]),
                   "missing_resolved": len(mdiff["resolved"])},
        "opinion_version": op["version"] if op else None,
    }
    rid = store.execute(
        "INSERT INTO supplement_reviews(case_id, created_at, actor, source, result_json) VALUES (?,?,?,?,?)",
        (case_id, result["created_at"], actor, source_name, json.dumps(result, ensure_ascii=False)),
    )
    result["id"] = rid
    store.audit("supplement.reviewed", case_id, f"s{rid}", actor=actor, source=source_name, files=len(new_ids),
                **result["counts"], opinion_version=result["opinion_version"])
    return result


def list_reviews(case_id: str) -> list[dict[str, Any]]:
    out = []
    for r in store.rows("SELECT * FROM supplement_reviews WHERE case_id=? ORDER BY id DESC", (case_id,)):
        res = json.loads(r["result_json"] or "{}")
        res["id"] = r["id"]
        out.append(res)
    return out
