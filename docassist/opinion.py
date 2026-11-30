"""Review opinion draft (검토 의견 초안): draft -> edit -> confirm (history) -> export HWPX/PDF.

Owner: stream S2a.

An opinion is a list of items. Each item has a head («[보완 요청 1] 운영요원 배치·이수 확인») and a
body whose last parenthesis cites file and page («… → 최신 배치계획·이수 확인 제출 (행사계획서 1쪽 ·
운영요원배치표 1쪽)»). The body text is the source of truth: citations are parsed from it on every
version, so a reviewer's edit keeps or changes them naturally, and the citation check verifies
each cited page against the documents in the store.

Every change is a new row in `opinions` (version 1, 2, ...); nothing is overwritten. Confirm records
status, actor, time and a snapshot of the judgments it was confirmed against, and writes `store.audit` (ids,
revision and counts only); export writes HWPX (kordoc generate) and PDF (kordoc render with Edge) into
`settings.exports_dir/<case id>/`.

A confirmed version is immutable: its file is rendered from its snapshot only (never from later judgments),
a confirmed file is never overwritten (a later export of it reserves a new, time-suffixed name atomically), and
«확정» again does nothing new. The snapshot keeps, per item, the effective verdict, and for an item a reviewer
decided the reviewer's note next to the machine's own verdict and reason, each labelled; the file shows both. It
also freezes the citations as resolved at confirmation, so a confirmed view keeps pointing at the documents it
cited even after a supplement replaced a file of the same name.

What the reviewer saw is what gets confirmed: the screen sends, with «확정» and «문구 확인함», the fingerprint of
the judgments it showed (judge.seen_key); inside the locked step a different fingerprint is refused with
«화면을 연 뒤 판정이 바뀌었습니다 …» (code «changed»).

The draft is deterministic: same judgments + same missing documents -> same text. A redraft («초안 다시 작성»
or after a supplement) keeps the reviewer's notes and the «[보완 확인]» items the current judgments still
bear out. Items the reviewer wrote or edited record the input revision they were written against (`by`,
`rev`); after a later input change the reviewer re-acknowledges them (`acknowledge`) before confirming.
Reviewer text and a draft a screen asks for are refused (409 «busy») while another operation changes the case
(supplement, re-judgment, type change): the revision they would record is the one that operation publishes.
Draft, confirm (of a draft) and export of a draft are refused (409) while model items still wait for the
background judge (docassist.model_queue): they would state 판단 유보 for items the model has not decided yet.

Confirm gate (`confirm_blockers`, checked inside confirm's locked step and shown by `view` as
`confirm_gate` next to the button), in the order to fix them: busy (a supplement, re-judgment or type change
of the case is running: nothing else is checked), pending, outdated (the latest judgment run does not match
the current input revision, program version and criteria table, judge.freshness), unverified (documents whose
re-read after an upgrade failed and that the reviewer has not compared with their originals), unreadable
(documents the engine could not read at all that the reviewer has not checked in their original files; their
«not found» findings are held too; both name every file they acknowledge), undecided (판단 유보 without a reviewer decision), redecide (a re-run
invalidated a reviewer decision on an item the machine now calls 충족, 불일치 or 보완 필요: the reviewer decides
again), unreviewed_criteria (a machine verdict on a criteria-pack item nobody has reviewed yet;
cleared by reviewing the item on the criteria screen and judging again, or by a reviewer decision on the item), stale
(a correction or re-judgment changed what the draft would say), citation (a cited page not found), uncited (a
request/check item cites nothing; findings that a document is missing, or that the event type is outside the
table, need no page, and «(제출 서류 없음)» is accepted), reack (reviewer text written before the input changed). Each refusal says in Korean what to do next
and is audited with its codes.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import time
from pathlib import Path
from typing import Any

from . import judge, kordoc_bridge, store
from .config import get_settings
from .models import DOC_TYPE_LABELS, DOC_TYPE_TAGS, VERDICT_LABELS, DocType, Verdict

store.register_schema(
    """
    CREATE TABLE IF NOT EXISTS opinions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        case_id TEXT,
        version INTEGER,
        status TEXT,              -- draft | confirmed
        kind TEXT,                -- auto | edit | redraft
        items_json TEXT,
        run_id TEXT,              -- judgment run the draft was built from
        parent INTEGER,           -- version this one was edited from
        actor TEXT,
        note TEXT,
        created_at REAL,
        confirmed_at REAL,
        confirmed_by TEXT,
        exports_json TEXT,
        snapshot_json TEXT        -- at confirm: the judgments the version was confirmed against (immutable)
    );
    CREATE UNIQUE INDEX IF NOT EXISTS ux_opinions_case_version ON opinions(case_id, version);
    """
)
store.register_columns("opinions", (("snapshot_json", "TEXT"),))

EDGE = os.environ.get("DOCASSIST_BROWSER", r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")

KIND_LABELS = {"auto": "자동 초안", "edit": "수정", "redraft": "보완 후 재작성"}
ACTOR_LABELS = {"reviewer": "담당자", "system": "자동"}
STATUS_LABELS = {"draft": "초안", "confirmed": "확정"}

MAX_CITES = 2
MAX_HEAD = 120
MAX_BODY = 1200

_CITE_ONE = re.compile(r"^(.*?)\s*(\d+)\s*쪽$")
# A reviewer's explicit «there is no page to cite»: the item states a document that was never submitted.
NO_SUBMISSION = "제출 서류 없음"
_NO_SUBMISSION_RE = re.compile(r"\(\s*제출\s*서류\s*없음\s*\)\s*$")


class OpinionError(RuntimeError):
    """User-facing problem (Korean message says what to do next). `status` is the HTTP status, `code` the reason
    code a screen can act on (e.g. «changed»: reload before trying again)."""

    def __init__(self, message: str, status: int = 400, code: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.code = code


PENDING_MSG = "판정 모델이 아직 판정하는 중입니다. 잠시 후 다시 누르세요."
OUTDATED_MSG = judge.OUTDATED_MSG
UNDECIDED_MSG = "판단 유보 {n}건({items})에 담당자 판단을 넣은 뒤 확정하세요. 기준 판정 표의 «수정»에서 판정과 사유를 적습니다."
STALE_MSG = "의견을 쓴 뒤 판정이 바뀌었습니다. «초안 다시 작성»으로 의견을 새로 만든 뒤 확정하세요."
UNCITED_MSG = ("근거 쪽 표시가 없는 항목 {n}건({heads})에 원문 위치를 적은 뒤 확정하세요. «수정»에서 문장 끝 괄호에 "
               "«행사계획서 1쪽»처럼 적습니다. 낸 적 없는 서류는 «(제출 서류 없음)»으로 적습니다.")
CITATION_MSG = "{problem}. 해당 문구의 쪽 표시를 고치거나 지운 뒤 다시 확정하세요."
REACK_MSG = ("자료가 바뀌기 전에 적은 담당자 문구 {n}건({heads})이 있습니다. 내용을 다시 확인하고 «문구 확인함»을 누른 뒤 "
             "확정하세요.")
NO_OPINION_MSG = "확정할 의견이 없습니다. 먼저 초안을 작성하세요."
NOT_LATEST_MSG = "최신 의견만 확정할 수 있습니다. 화면을 새로 고친 뒤 다시 확정하세요."
NOT_LATEST_ACK_MSG = "최신 의견만 확인할 수 있습니다. 화면을 새로 고친 뒤 «문구 확인함»을 다시 누르세요."
CHANGED_MSG = "화면을 연 뒤 판정이 바뀌었습니다. 새로 고친 화면을 확인한 뒤 확정하세요."
CHANGED_ACK_MSG = "화면을 연 뒤 판정이 바뀌었습니다. 새로 고친 화면을 확인한 뒤 «문구 확인함»을 누르세요."
BUSY_MSG = "다른 창에서 보완자료 반영이나 다시 판정이 진행 중입니다. 끝난 뒤 화면을 새로 고치고 확정하세요."
BUSY_ACK_MSG = "다른 창에서 보완자료 반영이나 다시 판정이 진행 중입니다. 끝난 뒤 화면을 새로 고치고 «문구 확인함»을 누르세요."
REDECIDE_MSG = ("판정 근거가 바뀌어 담당자 판단을 다시 받아야 하는 항목 {n}건({items})이 있습니다. 기준 판정 표의 «수정»에서 "
                "판정과 사유를 다시 적은 뒤 확정하세요.")
# an earlier revision: a machine verdict on a criteria-pack item that nobody has reviewed yet
UNREVIEWED_MSG = ("검수 전 기준 {n}건({items}) · «검토 기준» 화면에서 확인하세요. 항목을 검수하고 다시 판정하거나, 기준 판정 표의 "
                  "«수정»에서 담당자 판단을 넣은 뒤 확정하세요.")
UNVERIFIED_MSG = ("다시 읽지 못한 서류 {n}건({names})은 스캔·사진 부분을 확인하지 못했습니다. 원본과 대조한 뒤 «원문 대조 "
                  "확인함»을 누르거나, 원본 파일을 다시 넣고 다시 판정한 뒤 확정하세요.")
UNREADABLE_MSG = ("읽지 못한 서류 {n}건({names})의 내용은 판정에 쓰지 못했습니다. 암호·손상 없는 파일을 보완자료로 넣어 다시 "
                  "판정하거나, 원본 파일을 직접 확인하고 «원본 확인함»을 누른 뒤 확정하세요.")
# the same, for the gate pane: the files follow as a list (every file named; a long list folds behind «더 보기»)
UNVERIFIED_LEAD = ("다시 읽지 못한 서류 {n}건은 스캔·사진 부분을 확인하지 못했습니다. 아래 서류를 원본과 대조한 뒤 «원문 대조 "
                   "확인함»을 누르거나, 원본 파일을 다시 넣고 다시 판정한 뒤 확정하세요.")
UNREADABLE_LEAD = ("읽지 못한 서류 {n}건의 내용은 판정에 쓰지 못했습니다. 암호·손상 없는 파일을 보완자료로 넣어 다시 판정하거나, "
                   "아래 서류의 원본 파일을 직접 확인하고 «원본 확인함»을 누른 뒤 확정하세요.")
NO_VERSION_MSG = "확정할 의견 판 번호가 없습니다. 화면을 새로 고친 뒤 다시 확정하세요."
NO_VERSION_ACK_MSG = "확인할 의견 판 번호가 없습니다. 화면을 새로 고친 뒤 «문구 확인함»을 다시 누르세요."
BUSY_EDIT_MSG = "다른 창에서 보완자료 반영이나 다시 판정이 진행 중입니다. 끝난 뒤 화면을 새로 고치고 다시 저장하세요."
BUSY_DRAFT_MSG = "다른 창에서 보완자료 반영이나 다시 판정이 진행 중입니다. 끝난 뒤 화면을 새로 고치고 초안을 작성하세요."
# «사유» of a reviewer-decided row in a version confirmed, whose snapshot kept no note: the reviewer did
# write one (the route requires it); it is in the file exported at confirmation.
LEGACY_REASON = "판정 기록이 없는 확정본: 담당자 사유는 확정 당시 파일에 있음"
LEGACY_NOTE = ("확정 당시 판정 기록이 없는 판입니다. 확정할 때 저장한 파일의 "
               "«확인항목별 판정»을 함께 보세요.")
NO_MODEL_PREFIX = "판정 모델 미연결"   # model_judge.offline_reason
NO_MODEL_WHY = "기계가 판단하지 않은 항목"
REVIEWER_LABEL = "담당자 판단"       # the reviewer's decision in the item table of the opinion file
MACHINE_LABEL = "기계 판정"          # next to it: what the machine said (verdict and reason)


def _decided_judgments(case_id: str) -> list[dict[str, Any]]:
    """The case's judgments as one snapshot, refused (409) while any item still waits for the background
    judge. Draft, confirm and export build from this same snapshot, so the check and the text agree."""
    js = store.latest_judgments(case_id)
    if judge.has_pending(js):
        raise OpinionError(PENDING_MSG, 409)
    return js


# ---- helpers -----------------------------------------------------------------

def _doc_label(filename: str | None) -> str:
    return Path(filename or "문서").stem


def _effective(j: dict[str, Any]) -> str:
    return (j.get("override") or {}).get("verdict") or j["verdict"]


class _Items(dict):
    """The criteria items by id; `pack`: they come from a criteria pack. Topic and request texts are
    written in the table itself (`topic:`, `request:`), for the built-in example as for a pack."""

    pack = False
    doc_names: dict[str, Any] = {}


def _criteria_items() -> dict[str, dict[str, Any]]:
    table = judge.load_criteria()
    out = _Items((it["id"], it) for it in table.get("items", []))
    out.pack = bool(table.get("pack_id"))
    out.doc_names = table.get("doc_names") or {}
    return out


def _topic(item_id: str, title: str, crit: dict[str, dict[str, Any]]) -> str:
    return (crit.get(item_id) or {}).get("topic") or title  # its own topic, else its title


def _request(item_id: str, crit: dict[str, dict[str, Any]], verdict: str) -> str:
    if getattr(crit, "pack", False):  # a pack item: its own request, else «<제목> 확인 자료»
        it = crit.get(item_id) or {}
        if it.get("request"):
            return it["request"]
        if it.get("check") == "doc_present":  # «서류 있음»: the paper itself is what is asked for
            from .checks import doc_label

            return doc_label(str((it.get("params") or {}).get("doc") or ""), getattr(crit, "doc_names", {}))
        return f"{it.get('title') or item_id} 확인 자료"
    r = (crit.get(item_id) or {}).get("request")
    if r:
        return r
    return "내용을 맞춘 수정본" if verdict == Verdict.MISMATCH.value else "보완 자료"


def _names_paper(item: dict[str, Any], key: str) -> bool:
    """Whether a criteria item searches the paper `key` (its `docs`, a check's `doc` or `docs`)."""
    p = item.get("params") if isinstance(item.get("params"), dict) else {}
    return key in (item.get("docs") or []) or key in (p.get("docs") or []) or p.get("doc") == key


def _builtin_type(dt: str) -> DocType | None:
    try:
        return DocType(dt)
    except ValueError:
        return None


def _strip_tail(reason: str) -> str:
    """Drop trailing «· 담당자 확인» hints and «· 근거 …» locations; the opinion states the next step
    itself and cites pages in its own parenthesis."""
    r = re.sub(r"\s*·\s*(담당자 (원문 )?확인|잠시 후 다시 판정|설정 확인)\s*$", "", reason or "").strip()
    r = re.sub(r"\s*·\s*근거 [^·]*$", "", r).strip()
    return r or "판정 근거 부족"


def _model_reason(j: dict[str, Any], verdict: str) -> str | None:
    """«로컬 모델 판단 보완 필요(확률 0.91)» for a model judgment the model itself decided."""
    p = j.get("probability")
    if j.get("method") != "model" or p is None:
        return None
    return f"로컬 모델 판단 {VERDICT_LABELS[Verdict(verdict)]}(확률 {p:.2f})"


def _cites(evidence: list[dict[str, Any]]) -> list[str]:
    out: list[str] = []
    for ev in evidence or []:
        c = f"{_doc_label(ev.get('filename'))} {int(ev.get('page') or 1)}쪽"
        if c not in out:
            out.append(c)
        if len(out) >= MAX_CITES:
            break
    return out


def _with_cites(text: str, cites: list[str]) -> str:
    return f"{text} ({' · '.join(cites)})" if cites else text


def _trailing_group(body: str) -> tuple[int, str] | None:
    """(start index, inner text) of the balanced parenthesis group that ends the body, if any.
    Balanced scanning keeps file names such as «행사계획서(수정)» intact."""
    s = body.rstrip()
    if not s.endswith(")"):
        return None
    depth = 0
    for i in range(len(s) - 1, -1, -1):
        if s[i] == ")":
            depth += 1
        elif s[i] == "(":
            depth -= 1
            if depth == 0:
                return i, s[i + 1:-1]
    return None


def split_body(body: str) -> tuple[str, list[str]]:
    """Return (text, citation strings like «행사계획서 1쪽»).

    Only the parenthesis that ends the body is a citation group, its parts are separated by « · »
    (with spaces, so «안전·보험 계획 1쪽» stays one part), and the group is taken out of the text only
    when every part reads «<문서> N쪽». Any other parenthesis is the reviewer's own text and stays
    (so does the marker «(제출 서류 없음)»)."""
    body = body or ""
    g = _trailing_group(body)
    if g is None:
        return body.strip(), []
    start, inner = g
    parts = [p.strip() for p in inner.split(" · ")]
    if not parts or not all(_CITE_ONE.match(p) and _CITE_ONE.match(p).group(1).strip() for p in parts):
        return body.strip(), []
    return body[:start].strip(), parts


def _missing_cite(case_id: str, doc_type: str, label: str | None = None) -> list[str]:
    """Where the submission itself lists the missing document (e.g. 사용신청서 제출 서류 목록)."""
    known = _builtin_type(doc_type)
    label = DOC_TYPE_LABELS[known] if known is not None else (label or doc_type)
    blocks = sorted(store.case_blocks(case_id),
                    key=lambda b: (b.get("doc_type") != DocType.APPLICATION.value, b["filename"], b["page"], b["seq"]))
    for b in blocks:
        text = (b.get("text") or "").replace(" ", "")
        if label.replace(" ", "") in text:
            return [f"{_doc_label(b['filename'])} {b['page']}쪽"]
    return []


def _norm_label(s: str) -> str:
    return re.sub(r"\s+", "", s or "")


# ---- draft -------------------------------------------------------------------

def build_items(case_id: str, judgments: list[dict[str, Any]] | None = None,
                missing: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Deterministic draft items from non-met judgments and missing documents. A missing document that a
    merged file seems to hold is a check («[확인 필요]», citing the merged page), not a request."""
    case = store.get_case(case_id)
    if case is None:
        raise OpinionError("건을 찾지 못했습니다. 목록을 새로 고치세요.", 404)
    js = store.latest_judgments(case_id) if judgments is None else judgments
    miss = case["meta"].get("missing_docs", []) if missing is None else missing
    crit = _criteria_items()

    requests: list[dict[str, Any]] = []
    checks: list[dict[str, Any]] = []
    for j in js:
        v = _effective(j)
        if v == Verdict.MET.value:
            continue
        topic = _topic(j["item_id"], j.get("title", ""), crit)
        ov = j.get("override") or {}
        reason = _strip_tail(ov.get("note") or "담당자 판단") if ov.get("verdict") else _strip_tail(j.get("reason", ""))
        cites = _cites(j.get("evidence") or [])
        if v in (Verdict.MISMATCH.value, Verdict.SUPPLEMENT.value):
            if not ov.get("verdict"):
                reason = _model_reason(j, v) or reason
            requests.append({"kind": "request", "topic": topic, "reason": reason, "asks": [_request(j["item_id"], crit, v)],
                             "cites": cites, "item_ids": [j["item_id"]], "missing": [],
                             "area": (crit.get(j["item_id"]) or {}).get("area", j.get("area", "")),
                             "absent": list(j.get("absent") or [])})
        else:
            p, t = j.get("probability"), j.get("threshold")
            if j.get("method") == "model" and p is not None and t is not None and p < t:
                why = f"확신 낮음({p:.2f})"
            else:
                why = reason
            if not ov.get("verdict") and why.startswith(NO_MODEL_PREFIX):
                why = NO_MODEL_WHY   # the opinion is read outside the program: no word about its parts
            checks.append({"kind": "check", "topic": topic, "reason": why, "asks": ["담당자 원문 직접 확인"],
                           "cites": cites, "item_ids": [j["item_id"]], "missing": [],
                           "absent": list(j.get("absent") or []) if not ov.get("verdict") else []})

    # A missing document joins the request item of the same area (운영요원 배치 + 이수 확인).
    for m in miss:
        dt = m["doc_type"]
        known = _builtin_type(dt)  # a paper a criteria pack names is no built-in type: its own label
        tag = DOC_TYPE_TAGS[known] if known is not None else m.get("label", dt)
        label = m.get("label") or (DOC_TYPE_LABELS[known] if known is not None else dt)
        if known is None and getattr(crit, "pack", False):
            # a paper the pack names: the judge's items say whether it is there. Held items already ask the
            # reviewer to look (one check, not a second one and never a request beside it); items a reviewer
            # decided 충족 mean the paper was found, so nothing is requested.
            held = next((c for c in checks if dt in c.get("absent", [])), None)
            if held is not None:
                held["missing"].append(dt)
                continue
            naming = [j for j in js if _names_paper(crit.get(j["item_id"]) or {}, dt)]
            if naming and all(_effective(j) == Verdict.MET.value and (j.get("override") or {}).get("verdict")
                              for j in naming):
                continue
            if m.get("unread") and not any(dt in r.get("absent", []) for r in requests):
                checks.append({"kind": "check", "topic": label,
                               "reason": "읽지 못한 서류나 쪽에 있을 수 있음", "asks": ["담당자 원문 직접 확인"],
                               "cites": [], "item_ids": [], "missing": [dt]})
                continue
        if m.get("in_file"):  # located inside a merged file: the reviewer checks there, nothing is requested
            page = int(m.get("page") or 1)
            checks.append({"kind": "check", "topic": label, "reason": f"합본 파일 {m['in_file']} {page}쪽에 있을 수 있음",
                           "asks": ["담당자 원문 직접 확인"], "cites": [f"{_doc_label(m['in_file'])} {page}쪽"],
                           "item_ids": [], "missing": [dt]})
            continue
        if getattr(crit, "pack", False):  # an earlier revision: a pack item that itself finds the paper missing already asks for it
            own = next((r for r in requests if dt in r.get("absent", [])), None)
            if own is not None:
                own["missing"].append(dt)
                continue
        areas = {it.get("area") for it in crit.values() if dt in (it.get("docs") or [])}
        target = next((r for r in requests if r.get("area") in areas), None)
        if target is not None:
            target["topic"] = f"{target['topic']}·{tag}"
            target["reason"] = f"{target['reason']}, {tag} 누락"
            target["asks"].append(tag)
            target["missing"].append(dt)
        else:
            requests.append({"kind": "request", "topic": label, "reason": "필수 서류 미제출", "asks": [label],
                             "cites": _missing_cite(case_id, dt, label), "item_ids": [], "missing": [dt], "area": ""})

    items: list[dict[str, Any]] = []
    for n, r in enumerate(requests, 1):
        body = _with_cites(f"{r['reason']} → {'·'.join(r['asks'])} 제출", r["cites"])
        items.append({"kind": "request", "head": f"[보완 요청 {n}] {r['topic']}", "body": body,
                      "item_ids": r["item_ids"], "missing": r["missing"]})
    for c in checks:
        body = _with_cites(f"{c['reason']} → {c['asks'][0]}", c["cites"])
        items.append({"kind": "check", "head": f"[확인 필요] {c['topic']}", "body": body,
                      "item_ids": c["item_ids"], "missing": c["missing"]})
    return items


def resolved_items(case_id: str, resolved: list[dict[str, Any]], missing_resolved: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Notes for a redraft after a supplement: what the supplement resolved, with its citation."""
    crit = _criteria_items()
    out = []
    for r in resolved:
        before = VERDICT_LABELS.get(Verdict(r["before"]), r["before"])
        after = VERDICT_LABELS.get(Verdict(r["after"]), r["after"])
        body = _with_cites(f"보완자료로 해소 · {before} → {after}", _cites(r.get("evidence") or []))
        out.append({"kind": "resolved", "head": f"[보완 확인] {_topic(r['item_id'], r.get('title', ''), crit)}",
                    "body": body, "item_ids": [r["item_id"]], "missing": []})
    for m in missing_resolved:
        cites = []
        for d in m.get("documents", []):
            doc = store.get_document(d["id"]) if d.get("id") else None
            if doc is None or (doc.get("page_count") or 0) > 0:  # an unreadable file has no page to cite
                cites.append(f"{_doc_label(d['filename'])} 1쪽")
        cites = cites[:MAX_CITES]
        out.append({"kind": "resolved", "head": f"[보완 확인] {m['label']}", "body": _with_cites("빠진 서류 제출됨", cites),
                    "item_ids": [], "missing": [m["doc_type"]]})
    return out


# ---- storage -----------------------------------------------------------------

def _row_to_dict(r: dict[str, Any]) -> dict[str, Any]:
    r = dict(r)
    r["items"] = json.loads(r.pop("items_json") or "[]")
    r["exports"] = json.loads(r.pop("exports_json") or "{}")
    r["snapshot"] = json.loads(r.pop("snapshot_json", None) or "null")
    return r


def get_version(case_id: str, version: int | None = None) -> dict[str, Any] | None:
    if version is None:
        r = store.row("SELECT * FROM opinions WHERE case_id=? ORDER BY version DESC LIMIT 1", (case_id,))
    else:
        r = store.row("SELECT * FROM opinions WHERE case_id=? AND version=?", (case_id, int(version)))
    return _row_to_dict(r) if r else None


_CONFLICT = "다른 창에서 의견이 바뀌었습니다. 화면을 새로 고친 뒤 다시 수정하세요."


def _save(case_id: str, items: list[dict[str, Any]], kind: str, actor: str, parent: int | None = None,
          run_id: str | None = None, note: str = "") -> dict[str, Any]:
    """Insert the next version. Callers hold store._lock around their check + save."""
    latest = get_version(case_id)
    version = (latest["version"] if latest else 0) + 1
    try:
        store.execute(
            "INSERT INTO opinions(case_id, version, status, kind, items_json, run_id, parent, actor, note, created_at,"
            " exports_json) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (case_id, version, "draft", kind, json.dumps(items, ensure_ascii=False), run_id, parent, actor, note,
             store.now(), "{}"),
        )
    except sqlite3.IntegrityError as e:  # another writer took this version number
        raise OpinionError(_CONFLICT, 409) from e
    return get_version(case_id, version)  # type: ignore[return-value]


_TEXT_KEYS = ("kind", "head", "body", "item_ids", "missing")


def _text_of(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Items without the bookkeeping keys (`by`, `rev`): what the reader sees."""
    return [{k: it.get(k) for k in _TEXT_KEYS} for it in items]


def _is_reviewer_text(it: dict[str, Any]) -> bool:
    """Text a person wrote: their notes (only people add «note» items) and items they edited."""
    return it.get("kind") == "note" or it.get("by") == "reviewer"


def _carried(latest: dict[str, Any] | None, judgments: list[dict[str, Any]], case: dict[str, Any]) -> list[dict[str, Any]]:
    """Items a redraft keeps from the latest version: the reviewer's notes (with the revision they were
    written against), and «[보완 확인]» items the current judgments still bear out (their items met, their
    documents no longer missing)."""
    if not latest:
        return []
    eff = {j["item_id"]: _effective(j) for j in judgments}
    missing_now = {m["doc_type"] for m in (case.get("meta") or {}).get("missing_docs", [])}
    out = []
    for it in latest["items"]:
        if it.get("kind") == "note":
            out.append(dict(it))
        elif it.get("kind") == "resolved":
            ids, miss = it.get("item_ids") or [], set(it.get("missing") or [])
            if all(eff.get(i) == Verdict.MET.value for i in ids) and not (miss & missing_now):
                out.append(dict(it))
    return out


def _merge_extra(generated: list[dict[str, Any]], carried: list[dict[str, Any]],
                 extra: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Generated items, then «[보완 확인]» items (kept ones, then new), then the reviewer's notes; one copy each."""
    seen = {json.dumps(_text_of([it])[0], ensure_ascii=False, sort_keys=True) for it in generated}
    resolved, notes = [], []
    for it in [*carried, *extra]:
        key = json.dumps(_text_of([it])[0], ensure_ascii=False, sort_keys=True)
        if key in seen:
            continue
        seen.add(key)
        (notes if it.get("kind") == "note" else resolved).append(it)
    return [*generated, *resolved, *notes]


def _refuse_busy(case_id: str, action: str, actor: str, message: str) -> None:
    """Reviewer text and reviewer drafts wait while a supplement, re-judgment or type change of the case runs
    (audited with the code only): written then, they would be stamped with the revision that operation publishes
    although the screen showed the judgments from before it."""
    store.audit(action, case_id, case_id, actor=actor, reasons=["busy"])
    raise OpinionError(message, 409, "busy")


def draft(case_id: str, actor: str = "system", kind: str = "auto", extra: list[dict[str, Any]] | None = None,
          note: str = "", from_screen: bool = False) -> dict[str, Any]:
    """Create a draft version from the current judgments. Returns the opinion view.

    The new version keeps the reviewer's notes and the still-valid «[보완 확인]» items of the latest version
    (`_carried`); `extra` adds new ones (a supplement's resolved items, stamped with the current revision).
    If the latest version is an unchanged draft of the same kind built from the same judgment run,
    it is returned as is (opening the pane twice does not pile up versions). `from_screen` (a draft a screen
    asked for): refused while another operation changes the case (code «busy»); a supplement's own redraft runs
    inside its operation and is not."""
    if from_screen and store.case_busy(case_id):
        _refuse_busy(case_id, "opinion.draft_refused", actor, BUSY_DRAFT_MSG)
    js = _decided_judgments(case_id)
    generated = build_items(case_id, judgments=js)
    run_id = js[0]["run_id"] if js else None
    rev = store.input_rev(case_id)
    with store._lock:  # check + insert as one step (store's lock is re-entrant)
        if from_screen and store.case_busy(case_id):
            _refuse_busy(case_id, "opinion.draft_refused", actor, BUSY_DRAFT_MSG)
        latest = get_version(case_id)
        fresh = [{**it, "rev": rev} for it in (extra or [])]
        items = _merge_extra(generated, _carried(latest, js, store.get_case(case_id) or {}), fresh)
        if (latest and latest["kind"] == kind and latest["status"] == "draft" and latest["run_id"] == run_id
                and _text_of(latest["items"]) == _text_of(items)):
            return view(case_id, latest["version"])
        row = _save(case_id, items, kind, actor, parent=latest["version"] if latest else None, run_id=run_id,
                    note=note)
    store.audit("opinion.drafted", case_id, f"v{row['version']}", actor=actor, kind=kind, items=len(items),
                input_rev=rev)
    return view(case_id, row["version"])


def _clean_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not isinstance(items, list):
        raise OpinionError("의견 항목을 읽지 못했습니다. 화면을 새로 고친 뒤 다시 저장하세요.")
    out = []
    for it in items:
        if not isinstance(it, dict):
            continue
        head = re.sub(r"\s+", " ", str(it.get("head") or "")).strip()[:MAX_HEAD]
        body = re.sub(r"[ \t]+", " ", str(it.get("body") or "")).strip()[:MAX_BODY]
        if not head and not body:
            continue
        kind = it.get("kind") if it.get("kind") in ("request", "check", "resolved", "note") else "note"
        out.append({"kind": kind, "head": head, "body": body,
                    "item_ids": [str(x)[:20] for x in (it.get("item_ids") or [])][:20],
                    "missing": [str(x)[:20] for x in (it.get("missing") or [])][:20]})
    return out


def edit(case_id: str, items: list[dict[str, Any]], base_version: int | None, actor: str = "reviewer") -> dict[str, Any]:
    """Save the reviewer's text as a new version (the base version stays in the history). An item the
    reviewer added or changed records `by: reviewer` and the current input revision; an unchanged item keeps
    what it had (decided here, never taken from the client). Refused (code «busy») while another operation
    changes the case: during a re-judgment the revision is already the one it will publish, so text written
    against the judgments shown before would otherwise never need «문구 확인함»."""
    clean = _clean_items(items)
    if not clean:
        raise OpinionError("의견 항목이 모두 비어 있습니다. 한 항목 이상 적은 뒤 저장하세요.")
    with store._lock:  # busy check + version check + insert as one step
        if store.case_busy(case_id):
            _refuse_busy(case_id, "opinion.edit_refused", actor, BUSY_EDIT_MSG)
        rev = store.input_rev(case_id)
        latest = get_version(case_id)
        if latest is None:
            raise OpinionError("의견 초안이 아직 없습니다. 먼저 «초안 작성»을 누르세요.", 409)
        if base_version is not None and base_version != latest["version"]:
            raise OpinionError(_CONFLICT, 409)
        if clean == _text_of(latest["items"]):
            return view(case_id, latest["version"])
        before = {json.dumps(_text_of([it])[0], ensure_ascii=False, sort_keys=True): it for it in latest["items"]}
        stamped = []
        for it in clean:
            old = before.get(json.dumps(it, ensure_ascii=False, sort_keys=True))
            if old is not None:
                stamped.append({**it, **{k: old[k] for k in ("by", "rev") if k in old}})
            else:
                stamped.append({**it, "by": "reviewer", "rev": rev})
        row = _save(case_id, stamped, "edit", actor, parent=latest["version"], run_id=latest["run_id"])
    case = store.get_case(case_id)
    if case and case["status"] == "confirmed":  # the latest version is a draft again
        store.update_case(case_id, status="ready")
    changed = sum(1 for a, b in zip(clean, _text_of(latest["items"])) if a != b) + abs(len(clean) - len(latest["items"]))
    store.audit("opinion.edited", case_id, f"v{row['version']}", actor=actor, base=latest["version"],
                items=len(clean), changed=changed, input_rev=rev)
    return view(case_id, row["version"])


def _needs_ack(items: list[dict[str, Any]], rev: int) -> list[int]:
    """Indexes of reviewer text written against an earlier input revision (or of unknown revision)."""
    return [i for i, it in enumerate(items) if _is_reviewer_text(it) and it.get("rev") != rev]


def _refuse_ack(case_id: str, target: str, actor: str, code: str, message: str, status: int = 409) -> None:
    store.audit("opinion.ack_refused", case_id, target, actor=actor, reasons=[code])
    raise OpinionError(message, status, code)


def acknowledge(case_id: str, version: int | None, actor: str = "reviewer", seen: str | None = None,
                need_version: bool = False) -> dict[str, Any]:
    """«문구 확인함»: the reviewer has re-read their text after the input changed. Saves a new version whose
    reviewer items record the current input revision (the gate's «reack» blocker clears). `seen`: the
    fingerprint of the judgments the screen showed (judge.seen_key); a screen drawn before a change, or a case
    another operation is changing, is refused (codes «changed», «busy», audited). None: no screen involved.
    `need_version` (a screen asks): the version the screen shows must be named («no_version» otherwise)."""
    with store._lock:
        rev = store.input_rev(case_id)
        latest = get_version(case_id)
        if need_version and version is None:
            _refuse_ack(case_id, f"v{latest['version']}" if latest else "", actor, "no_version", NO_VERSION_ACK_MSG,
                        status=400)
        if latest is None:
            raise OpinionError("의견 초안이 아직 없습니다. 먼저 «초안 작성»을 누르세요.", 409)
        if version is not None and version != latest["version"]:  # a screen showing an older version (coded)
            _refuse_ack(case_id, f"v{latest['version']}", actor, "not_latest", NOT_LATEST_ACK_MSG)
        if latest["status"] == "confirmed":
            raise OpinionError("확정한 판은 바꾸지 않습니다. 고칠 내용이 있으면 «초안 다시 작성»으로 새 판을 만드세요.", 409)
        if store.case_busy(case_id):
            _refuse_ack(case_id, f"v{latest['version']}", actor, "busy", BUSY_ACK_MSG)
        if seen is not None and seen != judge.seen_key(case_id):
            _refuse_ack(case_id, f"v{latest['version']}", actor, "changed", CHANGED_ACK_MSG)
        todo = _needs_ack(latest["items"], rev)
        if not todo:
            return view(case_id, latest["version"])
        items = [{**it, "rev": rev} if i in todo else dict(it) for i, it in enumerate(latest["items"])]
        row = _save(case_id, items, "edit", actor, parent=latest["version"], run_id=latest["run_id"],
                    note="자료 변경 뒤 담당자 문구 확인")
    store.audit("opinion.acknowledged", case_id, f"v{row['version']}", actor=actor, base=latest["version"],
                items=len(todo), input_rev=rev)
    return view(case_id, row["version"])


# ---- citations ---------------------------------------------------------------

def _case_docs(case_id: str) -> list[dict[str, Any]]:
    return store.list_documents(case_id, include_superseded=True)


def _absence_items(judgments: list[dict[str, Any]]) -> set[str]:
    """Items whose finding is an absence: a document was not submitted, or the event type is outside the
    table. There is no page to cite for them."""
    return {j["item_id"] for j in judgments if j.get("absent") or j.get("guard") == "scope"}


def _is_absence(it: dict[str, Any], absent_ids: set[str]) -> bool:
    ids = it.get("item_ids") or []
    if ids:
        return all(i in absent_ids for i in ids)
    return bool(it.get("missing"))


def check_citations(case_id: str, items: list[dict[str, Any]],
                    judgments: list[dict[str, Any]] | None = None, as_of: float | None = None) -> dict[str, Any]:
    """Resolve every «파일 N쪽» citation against the store. Returns per-item results and problems. A request
    or check item without a citation is «uncited» unless its finding is an absence (_absence_items) or it
    ends with «(제출 서류 없음)». `as_of` (a confirmed version without frozen citations): only documents that
    existed then, preferring the ones current then, so a later file of the same name is never cited."""
    docs = _case_docs(case_id)
    if as_of is not None:
        docs = [d for d in docs if (d.get("created_at") or 0) <= as_of]
        later = {d["supersedes"] for d in _case_docs(case_id)
                 if d.get("supersedes") and (d.get("created_at") or 0) <= as_of}
        current_ids = {d["id"] for d in docs if d["id"] not in later}
    else:
        current_ids = {d["id"] for d in store.list_documents(case_id)}
    absent_ids = _absence_items(store.latest_judgments(case_id) if judgments is None else judgments)
    by_label: dict[str, list[dict[str, Any]]] = {}
    for d in docs:
        by_label.setdefault(_norm_label(_doc_label(d["filename"])), []).append(d)
    results = []
    problems = []
    for idx, it in enumerate(items):
        _, cites = split_body(it.get("body", ""))
        resolved = []
        for c in cites:
            m = _CITE_ONE.match(c)
            label, page = m.group(1).strip(), int(m.group(2))
            cands = sorted(by_label.get(_norm_label(label), []), key=lambda d: (d["id"] not in current_ids, -(d["version"] or 1)))
            ok = False
            doc = None
            for d in cands:
                pages = int(d["page_count"] or 0)
                # a file the engine could not read has no pages: its first page stands for the file itself
                unread = not d.get("parse_ok") and page == 1
                if 1 <= page <= max(pages, 1) and (pages or unread or store.list_blocks(d["id"], page)):
                    ok, doc = True, d
                    break
            entry = {"text": c, "label": label, "page": page, "ok": ok, "doc_id": doc["id"] if doc else None,
                     "filename": doc["filename"] if doc else None}
            resolved.append(entry)
            if not ok:
                problems.append({"item": idx, "head": it.get("head", ""), "citation": c,
                                 "message": f"«{c}»을(를) 제출 서류에서 찾지 못했습니다"})
        exempt = _is_absence(it, absent_ids) or bool(_NO_SUBMISSION_RE.search(it.get("body") or ""))
        results.append({"citations": resolved,
                        "uncited": not cites and it.get("kind") in ("request", "check") and not exempt})
    return {"ok": not problems, "problems": problems, "items": results}


# ---- views -------------------------------------------------------------------

def _version_summary(r: dict[str, Any]) -> dict[str, Any]:
    return {
        "version": r["version"], "status": r["status"], "status_label": STATUS_LABELS.get(r["status"], r["status"]),
        "kind": r["kind"], "kind_label": KIND_LABELS.get(r["kind"], r["kind"]), "actor": r["actor"],
        "created_at": r["created_at"], "confirmed_at": r["confirmed_at"], "confirmed_by": r["confirmed_by"],
        "items": len(r["items"]), "parent": r["parent"], "note": r["note"] or "",
        "exports": _export_links(r["case_id"], r["exports"]),
    }


def history(case_id: str) -> list[dict[str, Any]]:
    out = store.rows("SELECT * FROM opinions WHERE case_id=? ORDER BY version DESC", (case_id,))
    return [_version_summary(_row_to_dict(r)) for r in out]


def _frozen_check(r: dict[str, Any], js: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The citations of a confirmed version as resolved at confirmation (snapshot), else None."""
    cites = (r.get("snapshot") or {}).get("citations")
    if r["status"] != "confirmed" or not isinstance(cites, list) or len(cites) != len(r["items"]):
        return None
    items = [{"citations": c.get("citations") or [], "uncited": bool(c.get("uncited"))} for c in cites]
    return {"ok": all(x.get("ok") for c in items for x in c["citations"]), "problems": [], "items": items}


def view(case_id: str, version: int | None = None) -> dict[str, Any] | None:
    r = get_version(case_id, version)
    if r is None:
        return None
    # the rows, the fingerprint, the revision and the gate the screen will act on come from one snapshot: «원본
    # 확인함» sends the gate's documents back with this revision (judge.verify_documents)
    with store._lock:
        latest = get_version(case_id)
        js = store.latest_judgments(case_id)
        seen = judge.seen_key(case_id, js)
        rev = store.input_rev(case_id)
        check = _frozen_check(r, js)
        if check is None:  # a draft resolves now; a version confirmed before an earlier revision as of its confirmation
            check = check_citations(case_id, r["items"], js,
                                    as_of=r["confirmed_at"] if r["status"] == "confirmed" else None)
        stale = is_stale(case_id)
        with_table = judge.judged_with(case_id)
        is_latest = latest is not None and latest["version"] == r["version"]
        gate = None
        if is_latest and r["status"] != "confirmed":  # what still stands between this version and «확정»
            blockers = confirm_blockers(case_id, r, js, check=check, stale=stale)
            gate = {"ok": not blockers,
                    "blockers": [{k: b[k] for k in ("code", "message", "docs", "files", "lead") if k in b}
                                 for b in blockers]}
    ack = set(_needs_ack(r["items"], rev))
    items = []
    for i, (it, chk) in enumerate(zip(r["items"], check["items"])):
        text, cites = split_body(it["body"])
        items.append({**it, "text": text, "citations": chk["citations"], "uncited": chk["uncited"],
                      "reviewer": _is_reviewer_text(it), "needs_ack": i in ack})
    return {
        **_version_summary(r),
        "case_id": case_id,
        "latest_version": latest["version"] if latest else r["version"],
        "is_latest": is_latest,
        "stale": stale,
        # the table this version stands on: a confirmed version says what its snapshot recorded, a draft the table
        # the case was judged with (judge.judged_with), never simply the table in force now
        "example": bool(((r.get("snapshot") or {}).get("criteria") or {}).get("example"))
                   if r["status"] == "confirmed" and r.get("snapshot") else with_table["example"],
        # the table in force is another one than the case was judged with: the judgments did not change, the
        # standard did («다시 판정» first; a confirmed version simply stays what it was)
        "criteria_changed": not with_table["current"],
        "items": items,
        "check": {"ok": check["ok"], "problems": check["problems"]},
        "confirm_gate": gate,
        "seen": seen,  # sent back with «확정» and «문구 확인함» (judge.seen_key)
        "input_rev": rev,  # sent back with «원본 확인함» / «원문 대조 확인함» (judge.verify_documents)
        "lines": [f"{it['head']} — {it['body']}" if it["head"] else it["body"] for it in r["items"]],
    }


def is_stale(case_id: str) -> bool:
    """True when the judgments or missing documents changed since the last generated draft
    (e.g. a reviewer override or a re-judgment), so «초안 다시 작성» would give a different text.
    Only the generated request/check items are compared: resolved notes and the reviewer's own notes that a
    redraft carries over are not what build_items writes."""
    r = store.row("SELECT * FROM opinions WHERE case_id=? AND kind IN ('auto','redraft') ORDER BY version DESC LIMIT 1",
                  (case_id,))
    if r is None:
        return False
    generated = [it for it in _row_to_dict(r)["items"] if it.get("kind") in ("request", "check")]
    try:
        return _text_of(build_items(case_id)) != _text_of(generated)
    except OpinionError:
        return False


def _undecided(judgments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """판단 유보 items with no reviewer decision: the machine held them and no override records a verdict."""
    return [j for j in judgments if not j.get("pending") and j.get("verdict") == Verdict.DEFER.value
            and not (j.get("override") or {}).get("verdict")]


def _redecide(judgments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Items whose reviewer decision a re-run invalidated (judge.carry_plan `reask`) and that carry no new one,
    where the machine now gives a definite verdict (판단 유보 ones are already «undecided»)."""
    return [j for j in judgments if not j.get("pending") and j.get("reask") and j.get("verdict") != Verdict.DEFER.value
            and not (j.get("override") or {}).get("verdict")]


def _unreviewed(judgments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Items of a criteria pack nobody has reviewed yet (`unreviewed`) whose machine verdict
    stands: settled (충족, 불일치 or 보완 필요; a 판단 유보 is already «undecided») and no reviewer decision. An
    opinion is never confirmed on standards nobody looked at."""
    return [j for j in judgments if j.get("unreviewed") and not j.get("pending")
            and j.get("verdict") != Verdict.DEFER.value and not (j.get("override") or {}).get("verdict")]


def _first_and_more(names: list[str]) -> str:
    return names[0] + (f" 외 {len(names) - 1}건" if len(names) > 1 else "")


def confirm_blockers(case_id: str, row: dict[str, Any], judgments: list[dict[str, Any]], *,
                     check: dict[str, Any] | None = None, stale: bool | None = None) -> list[dict[str, Any]]:
    """Why the version `row` cannot be confirmed yet, in the order to fix them: [{code, message, status}].
    Empty when it can be. Codes: busy (another operation is changing the case: nothing else is checked),
    pending (only outdated is added: the model's results for an outdated run are never published, so «다시 판정»
    is what helps), outdated (re-judging changes everything below, so it comes first), unverified (documents whose
    OCR provenance could not be re-read), unreadable (documents the engine could not read at all, named until the
    reviewer checked their original files), undecided (판단 유보 without a reviewer decision; deciding changes the
    draft), redecide (a reviewer decision a re-run invalidated, on an item now 충족/불일치/보완 필요),
    unreviewed_criteria (a settled machine verdict on a criteria-pack item nobody has reviewed), stale,
    citation (a cited page not found), uncited (a request/check item cites nothing and is no absence finding),
    reack (reviewer text written before the input changed)."""
    if store.case_busy(case_id):
        return [{"code": "busy", "message": BUSY_MSG, "status": 409}]
    fresh = judge.freshness(case_id)
    if judge.has_pending(judgments):
        waiting = [{"code": "pending", "message": PENDING_MSG, "status": 409}]
        if not fresh["ok"]:  # the run the model is finishing is outdated (its results are never published)
            waiting.append({"code": "outdated", "status": 409, "message": fresh["message"], "why": fresh["why"]})
        return waiting
    out: list[dict[str, Any]] = []
    if not fresh["ok"]:
        out.append({"code": "outdated", "status": 409, "message": fresh["message"], "why": fresh["why"]})
    # «원본 확인함» acknowledges exactly the files these two blockers name: every one of them, in `message`,
    # and as `files` for the gate pane, which lists them under `lead` and folds a long list behind «더 보기»
    for code, docs, msg, lead in (("unverified", judge.unverified_documents(case_id), UNVERIFIED_MSG, UNVERIFIED_LEAD),
                                  ("unreadable", judge.unreadable_documents(case_id), UNREADABLE_MSG, UNREADABLE_LEAD)):
        if docs:
            out.append({"code": code, "status": 409, "docs": [d["id"] for d in docs],
                        "files": [{"id": d["id"], "filename": d["filename"]} for d in docs],
                        "message": msg.format(n=len(docs), names=", ".join(d["filename"] for d in docs)),
                        "lead": lead.format(n=len(docs))})
    und = _undecided(judgments)
    if und:
        names = [f"{j['item_id']} {j.get('title') or ''}".strip() for j in und]
        out.append({"code": "undecided", "status": 409, "items": [j["item_id"] for j in und],
                    "message": UNDECIDED_MSG.format(n=len(und), items=_first_and_more(names))})
    red = _redecide(judgments)
    if red:
        names = [f"{j['item_id']} {j.get('title') or ''}".strip() for j in red]
        out.append({"code": "redecide", "status": 409, "items": [j["item_id"] for j in red],
                    "message": REDECIDE_MSG.format(n=len(red), items=_first_and_more(names))})
    raw = _unreviewed(judgments)
    if raw:
        names = [f"{j['item_id']} {j.get('title') or ''}".strip() for j in raw]
        out.append({"code": "unreviewed_criteria", "status": 409, "items": [j["item_id"] for j in raw],
                    "message": UNREVIEWED_MSG.format(n=len(raw), items=_first_and_more(names))})
    if stale is None:
        stale = is_stale(case_id)
    if stale:
        out.append({"code": "stale", "status": 409, "message": STALE_MSG})
    chk = check if check is not None else check_citations(case_id, row["items"], judgments)
    if not chk["ok"]:
        out.append({"code": "citation", "status": 422, "message": CITATION_MSG.format(problem=chk["problems"][0]["message"])})
    uncited = [it.get("head") or "의견" for it, res in zip(row["items"], chk["items"]) if res["uncited"]]
    if uncited:
        out.append({"code": "uncited", "status": 422, "message": UNCITED_MSG.format(n=len(uncited),
                                                                                  heads=_first_and_more(uncited))})
    ack = _needs_ack(row["items"], store.input_rev(case_id))
    if ack:
        heads = [row["items"][i].get("head") or "의견" for i in ack]
        out.append({"code": "reack", "status": 409, "items": ack,
                    "message": REACK_MSG.format(n=len(ack), heads=_first_and_more(heads))})
    return out


# ---- confirm & export ---------------------------------------------------------

def _refuse(case_id: str, target: str, actor: str, codes: list[str], message: str, status: int) -> None:
    """Every refusal of «확정» goes through here: audited with its codes only, then raised (Korean next step)."""
    store.audit("opinion.confirm_refused", case_id, target, actor=actor, reasons=codes)
    raise OpinionError(message, status, codes[0] if codes else "")


def _snapshot(case_id: str, judgments: list[dict[str, Any]], check: dict[str, Any]) -> dict[str, Any]:
    """What a confirmed version states about the judgments, kept with it for good: per item the effective
    verdict and, for an item a reviewer decided, the reviewer's note (`note`) next to the machine's verdict and
    reason (`machine_verdict`, `reason`), evidence references and guard; the citations of the version's items as
    resolved now (`citations`, aligned with its items); the input revision, run, program version and criteria
    table it was confirmed against."""
    crit = judge.load_criteria()
    return {
        "input_rev": store.input_rev(case_id),
        "run_id": judgments[0]["run_id"] if judgments else None,
        "app_version": judge.__version__,
        "criteria": {"id": crit.get("id"), "version": crit.get("version"), "title": crit.get("title"),
                     "fp": judge.criteria_fingerprint(), "example": bool(crit.get("example"))},
        "summary": judge.summarize(judgments),
        "judgments": [{
            "item_id": j["item_id"], "title": j.get("title", ""), "verdict": _effective(j),
            "machine_verdict": j["verdict"], "overridden": bool((j.get("override") or {}).get("verdict")),
            "note": (j.get("override") or {}).get("note", "") if (j.get("override") or {}).get("verdict") else "",
            "reason": j.get("reason", ""), "guard": j.get("guard"),
            "evidence": [{"doc_id": e.get("doc_id"), "filename": e.get("filename"), "page": e.get("page"),
                          "block_id": e.get("block_id"), "ocr": bool(e.get("ocr"))} for e in j.get("evidence") or []],
        } for j in judgments],
        "citations": [{"citations": [{k: c.get(k) for k in ("text", "label", "page", "ok", "doc_id", "filename")}
                                     for c in res.get("citations") or []],
                       "uncited": bool(res.get("uncited"))} for res in check.get("items") or []],
    }


def confirm(case_id: str, version: int | None, actor: str = "reviewer", export_files: bool = True,
            seen: str | None = None, need_version: bool = False) -> dict[str, Any]:
    """Confirm the latest version: the gate is checked and the snapshot taken inside one locked step (nobody
    saves a new version, judgment run or input change in between). «확정» on a version that is already
    confirmed does nothing new: no new record, no new file. `seen`: the fingerprint of the judgments the screen
    showed (judge.seen_key); a different one is refused («changed»), so what the reviewer saw is what gets
    confirmed. None: no screen involved (internal callers that read and confirm in one step). `need_version`
    (a screen asks): the version the screen shows must be named («no_version» otherwise), so a fingerprint of
    unchanged judgments taken with an older version never confirms a newer, unseen text («not_latest»)."""
    with store._lock:
        js = store.latest_judgments(case_id)
        latest = get_version(case_id)
        target = f"v{latest['version']}" if latest else ""
        if need_version and version is None:
            _refuse(case_id, target, actor, ["no_version"], NO_VERSION_MSG, 400)
        if version is not None and latest is not None and version != latest["version"]:
            older = get_version(case_id, version)
            if older is not None and older["status"] == "confirmed":
                return {"opinion": view(case_id, version), "export": None, "already_confirmed": True}
            _refuse(case_id, target, actor, ["not_latest"], NOT_LATEST_MSG, 409)
        if latest is not None and latest["status"] == "confirmed":
            return {"opinion": view(case_id, latest["version"]), "export": None, "already_confirmed": True}
        if store.case_busy(case_id):
            _refuse(case_id, target, actor, ["busy"], BUSY_MSG, 409)
        if seen is not None and seen != judge.seen_key(case_id, js):
            _refuse(case_id, target, actor, ["changed"], CHANGED_MSG, 409)
        if judge.has_pending(js):
            _refuse(case_id, target, actor, ["pending"], PENDING_MSG, 409)
        if latest is None:
            _refuse(case_id, "", actor, ["no_opinion"], NO_OPINION_MSG, 409)
        check = check_citations(case_id, latest["items"], js)
        blockers = confirm_blockers(case_id, latest, js, check=check)
        if blockers:
            _refuse(case_id, target, actor, [b["code"] for b in blockers], blockers[0]["message"], blockers[0]["status"])
        snap = _snapshot(case_id, js, check)
        store.execute("UPDATE opinions SET status='confirmed', confirmed_at=?, confirmed_by=?, snapshot_json=? WHERE id=?",
                      (store.now(), actor, json.dumps(snap, ensure_ascii=False), latest["id"]))
        store.update_case(case_id, status="confirmed")
        store.audit("opinion.confirmed", case_id, f"v{latest['version']}", actor=actor, items=len(latest["items"]),
                    input_rev=snap["input_rev"], run_id=snap["run_id"])
    result: dict[str, Any] = {"opinion": None, "export": None}
    if export_files:
        try:
            result["export"] = export(case_id, latest["version"], actor=actor)
        except OpinionError as e:  # the confirm stands, the files wait
            result["export"] = {"ok": False, "errors": [str(e)]}
    result["opinion"] = view(case_id, latest["version"])
    return result


def _summary_line(s: dict[str, int]) -> str:
    if not s.get("total"):
        return "판정 전"
    order = [Verdict.MET, Verdict.MISMATCH, Verdict.SUPPLEMENT, Verdict.DEFER]
    return f"확인항목 {s['total']}건 · " + " · ".join(f"{v.label} {s.get(v.value, 0)}" for v in order)


def _case_summary_line(judgments: list[dict[str, Any]]) -> str:
    return _summary_line(judge.summarize(judgments))


def _fmt_time(ts: float | None) -> str:
    if not ts:
        return ""
    lt = time.localtime(ts)
    return f"{lt.tm_year}. {lt.tm_mon}. {lt.tm_mday}. {lt.tm_hour:02d}:{lt.tm_min:02d}"


def _md_cell(s: str) -> str:
    return str(s or "").replace("|", "／").replace("\n", " ")


def _reason_cell(overridden: bool, note: str | None, machine_verdict: str, reason: str) -> str:
    """«사유» of an item row: the machine's reason; for an item a reviewer decided, the reviewer's decision first
    and the machine's verdict and reason after it, each labelled («담당자 판단: … · 기계 판정 판단 유보: …»). `note`
    None: a version confirmed, whose snapshot kept no note (the reviewer wrote one; it is in the file
    exported then), so the row says where the reason is (LEGACY_REASON) instead of claiming none was written."""
    if not overridden:
        return reason
    try:
        label = VERDICT_LABELS[Verdict(machine_verdict)]
    except ValueError:
        label = machine_verdict or ""
    said = LEGACY_REASON if note is None else (note or "사유 기록 없음")
    return f"{REVIEWER_LABEL}: {said} · {MACHINE_LABEL} {label}: {reason}"


EXAMPLE_LINE = "적용 기준: 예시 기준(가상)"


def to_markdown(case_id: str, r: dict[str, Any], judgments: list[dict[str, Any]] | None = None) -> str:
    """The opinion file's text. A confirmed version is rendered from its snapshot only; a draft from
    `judgments` (the snapshot export checked; default: read now)."""
    case = store.get_case(case_id) or {}
    confirmed = r["status"] == "confirmed"
    snap = r.get("snapshot") if confirmed else None
    if snap:
        crit_line = f"{_md_cell((snap.get('criteria') or {}).get('title', ''))} {_md_cell((snap.get('criteria') or {}).get('version', ''))}"
        example = bool((snap.get("criteria") or {}).get("example"))
        summary = _summary_line(snap.get("summary") or {})
        rows = [(j["item_id"], j.get("title", ""), j["verdict"],
                 _reason_cell(bool(j.get("overridden")), j.get("note") if "note" in j else None,
                              j.get("machine_verdict", ""), j.get("reason", "")))
                for j in snap.get("judgments") or []]
    elif confirmed:  # confirmed before an earlier revision: no record of the judgments it was confirmed against
        crit_line, summary, rows = "확정 당시 기록 없음", "확정 당시 판정 기록 없음", None
        example = False
    else:
        js = store.latest_judgments(case_id) if judgments is None else judgments
        crit = judge.load_criteria()
        crit_line = f"{_md_cell(crit.get('title', ''))} {_md_cell(crit.get('version', ''))}"
        example = bool(crit.get("example"))
        summary = _case_summary_line(js)
        rows = []
        for j in js:
            ov = j.get("override") or {}
            rows.append((j["item_id"], j.get("title", ""), _effective(j),
                         _reason_cell(bool(ov.get("verdict")), ov.get("note") or "", j["verdict"],
                                      j.get("reason", ""))))
    if confirmed:
        who = ACTOR_LABELS.get(r["confirmed_by"], r["confirmed_by"])
        state = f"제{r['version']}판 · 확정 {_fmt_time(r['confirmed_at'])} · {who}"
    else:
        state = f"제{r['version']}판 · 초안(미확정) {_fmt_time(r['created_at'])}"
    lines = [
        "# 검토의견서", "",
        "| 항목 | 내용 |", "| --- | --- |",
        f"| 건 번호 | {_md_cell(case.get('case_no') or '없음')} |",
        f"| 건 이름 | {_md_cell(case.get('title') or '')} |",
        f"| 기준표 | {crit_line} |",
        f"| 판정 요약 | {_md_cell(summary)} |",
        f"| 의견 상태 | {_md_cell(state)} |",
        "", "## 검토 의견", "",
    ]
    if example:  # nobody takes the fictional example standard for a real one
        lines[lines.index("## 검토 의견") - 1:lines.index("## 검토 의견") - 1] = ["", EXAMPLE_LINE]
    if not r["items"]:
        lines.append("- 보완 요청 사항 없음")
    for it in r["items"]:
        text, cites = split_body(it["body"])
        lines.append(f"- {it['head'] or '의견'}")
        if text:
            lines.append(f"  - {text}")
        if cites:
            lines.append(f"  - 근거: {' · '.join(cites)}")
    lines += ["", "## 확인항목별 판정", ""]
    if rows is None:
        lines.append(f"- {LEGACY_NOTE}")
    else:
        lines += ["| 번호 | 확인항목 | 판정 | 사유 |", "| --- | --- | --- | --- |"]
        for item_id, title, v, reason in rows:
            lines.append(f"| {_md_cell(item_id)} | {_md_cell(title)} | "
                         f"{_md_cell(VERDICT_LABELS.get(Verdict(v), v))} | {_md_cell(reason)} |")
    lines += [
        "", "## 처리 기록", "",
        "- 프로그램이 판정 결과와 근거 쪽으로 초안을 작성하고 담당자가 확인·확정함",
        "- 자료 처리와 저장은 이 PC 안에서만 이루어짐 · 외부 전송 0건",
        "- 최종 판단은 담당자가 함",
        "",
    ]
    return "\n".join(lines)


def _exports_dir(case_id: str) -> Path:
    d = get_settings().exports_dir / case_id
    d.mkdir(parents=True, exist_ok=True)
    return d


def _export_links(case_id: str, exports: dict[str, Any]) -> dict[str, Any]:
    out = {}
    for fmt in ("hwpx", "pdf"):
        name = (exports or {}).get(fmt)
        if name:
            out[fmt] = {"name": name, "url": f"/api/cases/{case_id}/opinion/files/{name}"}
    if (exports or {}).get("errors"):
        out["errors"] = exports["errors"]
    return out


def _safe_stem(s: str) -> str:
    return re.sub(r"[^\w\-가-힣]+", "_", s).strip("_") or "case"


def _reserve_stem(out_dir: Path, stem: str) -> str:
    """A confirmed file is never overwritten, and two exports at the same moment never share a file: the name is
    reserved by creating its HWPX file exclusively (O_EXCL) before anything is rendered. The first export of a
    version gets the plain name, later ones a time suffix (and a counter); a name whose PDF exists is skipped."""
    base: str | None = None
    s, n = stem, 1
    while True:
        if not (out_dir / f"{s}.pdf").exists():
            try:
                fd = os.open(out_dir / f"{s}.hwpx", os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                pass
            else:
                os.close(fd)
                return s
        if base is None:
            base = f"{stem}_{time.strftime('%Y%m%d-%H%M%S')}"
            s = base
        else:
            n += 1
            s = f"{base}_{n}"


def export(case_id: str, version: int | None = None, formats: tuple[str, ...] = ("hwpx", "pdf"),
           actor: str = "reviewer") -> dict[str, Any]:
    """Write HWPX (and PDF rendered from it) for a version. Returns links and any errors. A confirmed version
    renders its snapshot (no current judgment is read, so it does not wait for the model) and never
    overwrites an earlier file; a draft renders the current judgments and replaces its own «_초안» file."""
    r = get_version(case_id, version)
    confirmed = r is not None and r["status"] == "confirmed"
    js = None if confirmed else _decided_judgments(case_id)  # the draft file lists every item's judgment: this snapshot
    if r is None:
        raise OpinionError("출력할 의견이 없습니다. 먼저 초안을 작성하세요.", 404)
    case = store.get_case(case_id) or {}
    stem = f"검토의견서_{_safe_stem(case.get('case_no') or case_id)}_v{r['version']}"
    out_dir = _exports_dir(case_id)
    stem = _reserve_stem(out_dir, stem) if confirmed else stem + "_초안"
    exports = dict(r["exports"] or {})
    for k in ("errors", "hwpx", "pdf"):  # links always describe this export run only
        exports.pop(k, None)
    errors: list[str] = []
    hwpx = out_dir / f"{stem}.hwpx"
    fresh = False
    engine_errors = (RuntimeError, OSError, subprocess.TimeoutExpired, kordoc_bridge.KordocUnavailable)
    try:
        kordoc_bridge.generate_hwpx(to_markdown(case_id, r, js), hwpx, preset="보고서")
        exports["hwpx"] = hwpx.name
        fresh = True
    except engine_errors:
        errors.append("HWPX 저장 실패 · 프로그램을 다시 켠 뒤 «출력»을 다시 누르고, 계속되면 전송본을 다시 풀어 설치하세요")
        if confirmed:  # give back the reserved name (still the empty reservation)
            try:
                if hwpx.stat().st_size == 0:
                    hwpx.unlink()
            except OSError:
                pass
    if "pdf" in formats and fresh:
        pdf = out_dir / f"{stem}.pdf"
        try:
            kordoc_bridge.render(hwpx, pdf, fmt="pdf", browser=EDGE if Path(EDGE).exists() else None)
            exports["pdf"] = pdf.name
        except engine_errors:
            errors.append("PDF 저장 실패 · Microsoft Edge 설치를 확인한 뒤 «출력»을 다시 누르세요 (HWPX는 저장됨)")
    if errors:
        exports["errors"] = errors
    exports["ts"] = store.now()
    store.execute("UPDATE opinions SET exports_json=? WHERE id=?", (json.dumps(exports, ensure_ascii=False), r["id"]))
    store.audit("opinion.exported", case_id, f"v{r['version']}", actor=actor,
                files=[exports.get(f) for f in ("hwpx", "pdf") if exports.get(f)], errors=len(errors))
    links = _export_links(case_id, exports)
    links["dir"] = str(out_dir)
    links["ok"] = not errors
    return links


def export_path(case_id: str, name: str) -> Path | None:
    """Resolve a download name inside the case's export folder (no path traversal)."""
    if not name or Path(name).name != name:
        return None
    p = (get_settings().exports_dir / case_id / name)
    try:
        p.resolve().relative_to((get_settings().exports_dir / case_id).resolve())
    except ValueError:
        return None
    return p if p.is_file() else None
