"""Reviewer comparison support (담당자 비교평가): reviewer name, active review time, export.

Evaluation sessions only; nothing here changes how cases are judged.

  - Reviewer name (평가용 담당자 이름): a small local settings table. When set, it is the `actor` of
    judgment overrides, opinion edits/confirmations and supplement reviews (`actor`), and the page
    records review time. When empty, the app behaves exactly as before (actor «reviewer», no timing).
  - Active review time: while a case view is visible and the window focused, the page sends a beat
    every 20-30 s with the active seconds it counted. The server keeps first_open, last_beat and the
    accumulated seconds per (case, reviewer); one beat is credited at most BEAT_MAX seconds and never
    more than the wall time since the previous beat, so a stuck or replayed page cannot inflate it.
  - Confirm time: the latest «opinion.confirmed» audit entry of the case (by this reviewer if any).
  - Export: app/criteria version, reviewer and per case the times, AI vs final verdict per item,
    override and defer counts. Read by tools/evaluate.py reviewers.
"""

from __future__ import annotations

import re
from typing import Any

from . import __version__, models, store

SCHEMA = """
CREATE TABLE IF NOT EXISTS eval_settings (
    key TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS review_time (
    case_id TEXT,
    reviewer TEXT,
    first_open REAL,
    last_beat REAL,
    active_seconds REAL DEFAULT 0,
    beats INTEGER DEFAULT 0,
    PRIMARY KEY (case_id, reviewer)
);
"""
store.register_schema(SCHEMA)

DEFAULT_ACTOR = "reviewer"
BEAT_MAX = 60.0       # seconds credited per beat at most (the page beats every 20-30 s)
BEAT_SLACK = 5.0      # clock jitter allowed on top of the wall time since the previous beat
NAME_MAX = 40
_CTRL = re.compile(r"[\x00-\x1f\x7f<>\"'`]")


def _ensure(c: Any) -> None:
    c.executescript(SCHEMA)


def reviewer() -> str:
    """The evaluation reviewer name, or "" when evaluation mode is off."""
    with store.connect() as c:
        _ensure(c)
        r = c.execute("SELECT value FROM eval_settings WHERE key='reviewer'").fetchone()
    return (r["value"] if r else "") or ""


def clean_name(name: str) -> str:
    return re.sub(r"\s+", " ", _CTRL.sub("", str(name or ""))).strip()[:NAME_MAX]


def set_reviewer(name: str) -> str:
    """Set (or with "" clear) the evaluation reviewer name. Returns the stored name."""
    n = clean_name(name)
    with store.connect() as c:
        _ensure(c)
        c.execute("INSERT INTO eval_settings(key, value) VALUES ('reviewer', ?) "
                  "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (n,))
    store.audit("eval.reviewer", None, "reviewer", actor=n or DEFAULT_ACTOR, name=n)
    return n


def actor(default: str = DEFAULT_ACTOR) -> str:
    """Actor recorded for reviewer actions: the evaluation reviewer name when set, else `default`."""
    try:
        return reviewer() or default
    except Exception:  # noqa: BLE001 - an audit label must never break the action itself
        return default


def beat(case_id: str, active_seconds: float) -> dict[str, Any]:
    """Credit active review seconds to (case, current reviewer). No-op when evaluation mode is off."""
    name = reviewer()
    if not name:
        return {"recording": False}
    now = store.now()
    try:
        secs = float(active_seconds)
    except (TypeError, ValueError):
        secs = 0.0
    secs = max(0.0, min(secs, BEAT_MAX))
    with store.connect() as c:
        _ensure(c)
        r = c.execute("SELECT * FROM review_time WHERE case_id=? AND reviewer=?", (case_id, name)).fetchone()
        if r is None:
            c.execute("INSERT INTO review_time(case_id, reviewer, first_open, last_beat, active_seconds, beats)"
                      " VALUES (?,?,?,?,?,1)", (case_id, name, now, now, secs))
            total, first = secs, now
        else:
            secs = min(secs, max(0.0, now - (r["last_beat"] or now)) + BEAT_SLACK)
            total = (r["active_seconds"] or 0.0) + secs
            first = r["first_open"]
            c.execute("UPDATE review_time SET last_beat=?, active_seconds=?, beats=beats+1 WHERE case_id=? AND reviewer=?",
                      (now, total, case_id, name))
    return {"recording": True, "reviewer": name, "credited": round(secs, 1), "active_seconds": round(total, 1),
            "first_open": first}


def confirmed_at(case_id: str, name: str = "") -> float | None:
    """Time of the latest opinion confirmation of the case (by `name` when that reviewer confirmed)."""
    rows = store.rows("SELECT ts, actor FROM audit WHERE case_id=? AND action='opinion.confirmed' ORDER BY id DESC",
                      (case_id,))
    mine = [r for r in rows if name and r["actor"] == name]
    pick = (mine or rows)[:1]
    return pick[0]["ts"] if pick else None


class ExportPending(RuntimeError):
    """A case still has model items 판정 중: a placeholder must not be exported as a real 판단 유보."""

    MESSAGE = "판정 모델이 아직 판정하는 항목이 있습니다. 검토 건 목록에서 «판정 중»이 모두 사라진 뒤 다시 내보내세요."

    def __init__(self) -> None:
        super().__init__(self.MESSAGE)


PRACTICE_SOURCE_PREFIX = models.PRACTICE_SOURCE_PREFIX  # bundled practice cases (routes_app.SAMPLE_SOURCE_PREFIX)


def is_practice(case: dict[str, Any]) -> bool:
    """A bundled fictional practice case (first-use card or «가상 사례 불러오기»): never part of a comparison."""
    return str(case.get("source") or "").startswith(PRACTICE_SOURCE_PREFIX)


def export() -> dict[str, Any]:
    """Comparison record of every case in this data folder for the current reviewer, practice cases left out.
    Raises ExportPending while any case has items still waiting for the background judge."""
    from .judge import has_pending, load_criteria

    name = reviewer()
    crit = load_criteria()
    times: dict[str, dict[str, Any]] = {}
    with store.connect() as c:
        _ensure(c)
        for r in c.execute("SELECT * FROM review_time WHERE reviewer=?", (name or DEFAULT_ACTOR,)):
            times[r["case_id"]] = dict(r)
    snapshot = [(case, store.latest_judgments(case["id"]))
                for case in sorted(store.list_cases(), key=lambda x: (x.get("case_no") or "", x["created_at"] or 0))
                if not is_practice(case)]
    if any(has_pending(js) for _, js in snapshot):
        raise ExportPending()
    cases = []
    for case, js in snapshot:
        items = []
        for j in js:
            ov = j.get("override") or {}
            items.append({"item_id": j["item_id"], "ai_verdict": j["verdict"],
                          "final_verdict": ov.get("verdict") or j["verdict"], "overridden": bool(ov.get("verdict")),
                          "method": j.get("method"), "pending": bool(j.get("pending"))})
        t = times.get(case["id"], {})
        first = t.get("first_open")
        conf = confirmed_at(case["id"], name)
        cases.append({
            "case_no": case.get("case_no") or "",
            "case_id": case["id"],
            "title": case.get("title") or "",
            "first_open": first,
            "confirmed_at": conf,
            "active_seconds": round(float(t.get("active_seconds") or 0.0), 1),
            "wall_seconds": round(conf - first, 1) if first and conf and conf >= first else None,
            "beats": int(t.get("beats") or 0),
            "override_count": sum(1 for i in items if i["overridden"]),
            "defer_count": sum(1 for i in items if i["ai_verdict"] == "defer"),
            "final_defer_count": sum(1 for i in items if i["final_verdict"] == "defer"),
            "missing_docs": [m["doc_type"] for m in (case.get("meta") or {}).get("missing_docs", [])],
            "items": items,
        })
    return {
        "kind": "docassist-review-log",
        "format": 1,
        "app_version": __version__,
        "criteria": {"id": crit.get("id"), "version": crit.get("version")},
        "reviewer": name,
        "exported_at": store.now(),
        "cases": cases,
    }
