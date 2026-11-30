"""Shared vocabulary and data shapes. Every module speaks these types.

Codes are English; labels shown to users are Korean.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any


class Verdict(str, Enum):
    MET = "met"
    MISMATCH = "mismatch"
    SUPPLEMENT = "supplement"
    DEFER = "defer"

    @property
    def label(self) -> str:
        return VERDICT_LABELS[self]


VERDICT_LABELS = {
    Verdict.MET: "충족",
    Verdict.MISMATCH: "불일치",
    Verdict.SUPPLEMENT: "보완 필요",
    Verdict.DEFER: "판단 유보",
}

# Fixed choice order for the model judge (letters keep each choice a single token).
VERDICT_CHOICES: list[Verdict] = [Verdict.MET, Verdict.MISMATCH, Verdict.SUPPLEMENT, Verdict.DEFER]


class DocType(str, Enum):
    APPLICATION = "application"          # 시설 사용 신청서
    PLAN = "plan"                        # 행사계획서
    SCHEDULE = "schedule"                # 행사일정표
    STAFFING = "staffing"                # 운영요원 배치표
    QUALIFICATION = "qualification"      # 교육 이수 확인서
    INSURANCE = "insurance"              # 배상책임보험 가입증명서
    SAFETY = "safety"                    # 안전관리계획서 (별도 제출 시)
    OTHER = "other"                      # 기타

    @property
    def label(self) -> str:
        return DOC_TYPE_LABELS[self]


DOC_TYPE_LABELS = {
    DocType.APPLICATION: "시설 사용 신청서",
    DocType.PLAN: "행사계획서",
    DocType.SCHEDULE: "행사일정표",
    DocType.STAFFING: "운영요원 배치표",
    DocType.QUALIFICATION: "교육 이수 확인서",
    DocType.INSURANCE: "배상책임보험 가입증명서",
    DocType.SAFETY: "안전관리계획서",
    DocType.OTHER: "기타",
}

# Short tags used on document chips in the UI.
DOC_TYPE_TAGS = {
    DocType.APPLICATION: "신청서",
    DocType.PLAN: "행사 계획",
    DocType.SCHEDULE: "일정표",
    DocType.STAFFING: "배치표",
    DocType.QUALIFICATION: "이수 확인",
    DocType.INSURANCE: "보험 증빙",
    DocType.SAFETY: "안전 계획",
    DocType.OTHER: "기타",
}

# Field keys extracted from documents. Shared by rules, model judge, opinion and autofill.
# key -> (Korean label, value kind, unit printed after a number: 명, 원, 개 or "")
FIELD_KEYS: dict[str, tuple[str, str, str]] = {
    "org_name": ("기관명", "text", ""),
    "application_kind": ("신청 구분", "text", ""),          # 신규 / 변경
    "event_name": ("행사명", "text", ""),
    "event_type": ("행사 유형", "text", ""),                # 예: 일반단체 · 야외형
    "period_start": ("행사 시작일", "date", ""),            # ISO yyyy-mm-dd
    "period_end": ("행사 종료일", "date", ""),
    "target": ("참가 대상", "text", ""),
    "participants": ("참가 인원", "int", "명"),
    "venue": ("행사 장소", "text", ""),
    "staff_count": ("운영요원 수", "int", "명"),
    "staffing_basis": ("배치표 기준 인원", "int", "명"),
    "staff_qualifications": ("운영요원 이수 교육", "text", ""),
    "safety_staff_count": ("안전요원 수", "int", "명"),
    "manager_name": ("현장 책임자", "pii", ""),
    "manager_contact": ("현장 책임자 연락처", "pii", ""),
    "insurance_joined": ("보험 가입", "bool", ""),
    "insurance_start": ("보장 시작일", "date", ""),
    "insurance_end": ("보장 종료일", "date", ""),
    "insurance_person_limit": ("대인 보장 금액(원)", "int", "원"),
    "setup_plan": ("시설물 설치", "text", ""),
    "night_programs": ("야간 프로그램", "text", ""),
    "program_units": ("세부 프로그램 수", "int", "개"),
    # which record an insurance certificate is (judge.CaseContext.same_record): read from insurance documents only
    "insurance_policy_no": ("증권 번호", "text", ""),        # normalised: no spaces or separators, upper case
    "insurer": ("보험사", "text", ""),
    "insured": ("피보험자", "text", ""),
}

# Keys that identify an evidence record rather than state a fact the criteria judge. They are never offered to
# autofill and never given to the judgment model.
RECORD_KEYS = frozenset({"insurance_policy_no", "insurer", "insured"})

# ---- finite vocabularies the audit records are checked against (store.AUDIT_FIELDS) ------------------------
# tests/test_d12f_lifecycle.py derives each set from the code that writes the values, so a new code fails a test.
# code guards on a judgment (Judgment.guard)
GUARDS = frozenset({"scan", "scope", "missing", "merged"})
# what changed in a machine reading a reviewer decision was made against (judge.basis_changes)
CHANGE_CODES = frozenset({"verdict", "guard", "reason", "deciding", "documents", "evidence", "unknown"})
# why «확정», «문구 확인함», a draft, an edit or «원본 확인함» was refused: the confirm gate's blocker codes
# (opinion.confirm_blockers) and the refusal codes (opinion.confirm / acknowledge / draft / edit, judge.verify_documents)
REFUSAL_CODES = frozenset({
    "busy", "pending", "outdated", "unverified", "unreadable", "undecided", "redecide", "stale", "citation", "uncited",
    "reack", "no_version", "not_latest", "changed", "no_opinion", "no_docs", "no_rev",
    # an earlier revision: a machine verdict on a check item of a criteria pack that no person has reviewed yet
    "unreviewed_criteria"})
# what a change to a criteria pack touched (criteria_pack, audit «pack.item_changed»)
PACK_CHANGES = frozenset({"created", "updated", "deleted", "review_all"})
# the item fields the criteria screen may change (routes_packs PUT/POST body)
PACK_ITEM_FIELDS = frozenset({"title", "area", "question", "evidence", "docs", "method", "check", "params",
                              "enabled", "reviewed"})
# why reading a stored copy again failed (pipeline.reread_old_documents)
REREAD_CODES = frozenset({"missing_file", "parse_failed", "engine_failed"})
# the judgment model server's states (model_server.ModelServer.status)
MODEL_STATES = frozenset({"ready", "starting", "error", "not_installed", "offline", "blocked"})
# why pairing the browser helper was refused (autofill pairing exchange)
PAIR_REFUSALS = frozenset({"limited", "withdrawn", "bad"})
# how an opinion version was drafted (opinion.draft)
OPINION_KINDS = frozenset({"auto", "redraft"})
# what the offline guard refused (netguard in Python, guards/offline-guard.cjs in node)
NET_KINDS = frozenset({
    "connect", "bind", "dns", "dns.reverse", "browser", "unknown", "sendto", "net.connect", "tls.connect",
    "http.request", "https.request", "dns.lookup", "dns.resolve", "listen", "udp.send", "udp.connect", "fetch",
    "websocket", "node", "node.unreadable"})
NET_SOURCES = frozenset({"python", "node"})
# exception class names an audit «kind» may hold besides the ASCII «…Error» and «…Exception» names (J-9): the
# program's own classes that end otherwise (tests/test_d12g_guards.py reads them back from the code) and the standard
# ones the program can meet (Python, zipfile, subprocess, httpx)
EXCEPTION_CODES = frozenset({
    "Blocked", "CaseBusy", "ConnectBlocked", "ExportPending", "KordocUnavailable", "LLMOffline", "LookupBlocked",
    "NonLoopbackURL", "StepFailed", "VerifyRefused",
    "SystemExit", "KeyboardInterrupt", "GeneratorExit", "StopIteration", "StopAsyncIteration", "BadZipFile",
    "LargeZipFile", "TimeoutExpired", "ConnectTimeout", "ReadTimeout", "WriteTimeout", "PoolTimeout",
    "TooManyRedirects", "UnsupportedProtocol", "InvalidURL"})
# the source labels of practice cases (review_log.PRACTICE_SOURCE_PREFIX + a bundle file name)
PRACTICE_SOURCE_PREFIX = "가상 사례 · "


@dataclass
class Evidence:
    """A pointer into a document: what the judgment or value is based on."""

    doc_id: str
    filename: str
    page: int
    snippet: str
    block_id: int | None = None
    doc_type: str | None = None
    score: float | None = None
    ocr: bool = False              # the text was recognised from a scanned area or photo (shown with the OCR mark)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# Label of the OCR mark on screen (values, evidence and blocks read from a scan or photo).
OCR_MARK = "스캔 인식"


@dataclass
class FieldValue:
    key: str
    value: str                     # normalized (dates ISO, ints as digits, bool "true"/"false")
    raw: str
    doc_id: str
    page: int
    snippet: str
    confidence: float
    method: str = "rule"           # rule | model | manual
    block_id: int | None = None
    doc_type: str | None = None
    filename: str | None = None
    ocr: bool = False              # read from text recognised from a scan (any block the value joins)

    @property
    def label(self) -> str:
        return FIELD_KEYS.get(self.key, (self.key, "text"))[0]

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["label"] = self.label
        return d


@dataclass
class Judgment:
    item_id: str
    title: str
    verdict: Verdict
    method: str                    # rule | model | none
    reason: str                    # one line shown in the table (사유)
    probability: float | None = None          # probability of the chosen verdict (model only)
    probs: dict[str, float] | None = None     # verdict code -> probability (model only)
    threshold: float | None = None
    evidence: list[Evidence] = field(default_factory=list)
    area: str = ""
    basis: str = ""
    pending: bool = False          # placeholder: the model item is still queued for the background judge
    engine: str | None = None      # model items: how the probability was computed (native-reuse | chat | native)
    # why a code guard held the item for a person (None = not held): scan (a value or a «not found» rests on
    # text read from a scan or photo, or on a page without text), scope (event type outside the table),
    # missing (a document searched for «not found» was not submitted), merged (the document may sit inside a
    # merged file)
    guard: str | None = None
    absent: list[str] = field(default_factory=list)   # document types whose absence decides the finding
    # versioned key of what was judged (judge.deciding_key; model items: model_judge.input_key)
    deciding: str | None = None
    # a reviewer decision on this item was invalidated by a re-run ({previous, changed}); the confirm gate asks
    # for a new decision until the reviewer records one (judge.carry_plan)
    reask: dict[str, Any] | None = None
    # the check item comes from a criteria pack and no person has reviewed it yet (`reviewed: false` in
    # the table); the screens mark it «검수 전» and the confirm gate names a machine verdict on it
    unreviewed: bool = False
    # a criteria pack's item as it was defined when judged (judge.item_key); None for the built-in table. A reviewer
    # decision carries onto a re-run only when it is unchanged
    defn: str | None = None
    # Rule items only, never serialised: the values (FieldValue) and text (Evidence) the verdict rests on. The
    # scan guard (rules.scan_guard) reads it; empty means «the evidence list».
    decided_by: list[Any] = field(default_factory=list, repr=False, compare=False)

    def to_dict(self) -> dict[str, Any]:
        return {
            **({"defn": self.defn} if self.defn else {}),
            "item_id": self.item_id,
            "title": self.title,
            "area": self.area,
            "basis": self.basis,
            "verdict": self.verdict.value,
            "verdict_label": self.verdict.label,
            "method": self.method,
            "reason": self.reason,
            "probability": self.probability,
            "probs": self.probs,
            "threshold": self.threshold,
            "evidence": [e.to_dict() for e in self.evidence],
            "pending": self.pending,
            "engine": self.engine,
            "guard": self.guard,
            "absent": list(self.absent),
            "deciding": self.deciding,
            "reask": self.reask,
            "unreviewed": self.unreviewed,
        }


@dataclass
class Block:
    page: int
    seq: int
    kind: str                      # heading | paragraph | table | list | image | other
    text: str
    table: list[list[str]] | None = None
    bbox: dict[str, float] | None = None   # {x, y, width, height} in page points (PDF origin bottom-left)
    styled: bool = True                     # False when the text came from OCR of a scanned area
    ocr_confidence: float | None = None     # mean OCR line confidence for OCR-derived blocks
    # [start, end) character ranges of `text` that came from OCR lines (kordoc_bridge._mark_ocr). A mostly
    # typed block can still hold an OCR line; values inside these ranges count as read from a scan.
    ocr_spans: list[list[int]] | None = None


@dataclass
class ParsedDoc:
    ok: bool
    file_type: str
    page_count: int
    blocks: list[Block]
    error: str | None = None
    markdown: str = ""
    # pages with nothing on them: no block, no text and no image the engine read (PDF page quality), and no kordoc
    # warning that the page may hold unread content; such a page is not unread image content (rules._blank_page)
    blank_pages: list[int] = field(default_factory=list)
    # pages holding an OCR line that could not be placed in any block (kordoc_bridge._mark_ocr): a search over
    # such a page cannot be trusted (rules._unread_markers)
    ocr_unplaced: list[int] = field(default_factory=list)
    # what the engine saw but DocAssist cannot read (kordoc_bridge.unread_state): {"doc": [codes], "pages":
    # {"<page>": [codes]}}; a «not found» over such a page or document is held (rules._unread_markers)
    unread: dict[str, Any] = field(default_factory=lambda: {"doc": [], "pages": {}})
