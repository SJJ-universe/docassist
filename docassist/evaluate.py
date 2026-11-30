"""Evaluation harness (검증): scores the pipeline against an evaluation set with known answers.

An evaluation set is a folder with zip bundles and `gold.json` (see samples/make_eval_set.py for the
fictional stand-in; the real set of de-identified bundles uses the same layout). Each
bundle is ingested into its own temporary data folder, exactly as the app would ingest it, and the
stored results are compared with the gold answers:

  - document types: accuracy and confusion matrix (gold type x predicted type)
  - missing required documents: precision and recall over (case, document type)
  - verdicts: 4x4 confusion matrix, exact agreement, problem detection recall/precision in two
    variants (판단 유보 counts as flagged / strict: only 불일치·보완 필요 count), 판단 유보 rate
  - evidence location: top-1 and any-of-top-3 citation on the gold document type + page
  - per-case processing time (ingest + judge) and failures
  - optional: agreement and Cohen's kappa against an external baseline CSV (case_no,item_id,verdict),
    e.g. the verdicts of another tool. Nothing here calls any service.

Reviewer comparison (담당자 비교평가): `analyse_reviewers` reads the exports written by the app
(GET /api/eval/export) and the manual review sheet (docs/eval/수기검토_기록지.csv) and reports
inter-reviewer agreement (pairwise %, Fleiss' kappa for 3+ reviewers), agreement with gold, and the
median active review time with the tool against the manual baseline.

Reports for people are Korean markdown; the JSON results keep English keys.
"""

from __future__ import annotations

import contextlib
import csv
import io
import itertools
import json
import platform
import statistics
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Iterator

from . import __version__
from .models import DOC_TYPE_LABELS, DocType

VERDICTS = ["met", "mismatch", "supplement", "defer"]
VERDICT_KO = {"met": "충족", "mismatch": "불일치", "supplement": "보완 필요", "defer": "판단 유보", "absent": "결과 없음"}
_KO_TO_CODE = {"충족": "met", "불일치": "mismatch", "보완필요": "supplement", "판단유보": "defer"}
PROBLEM = {"mismatch", "supplement", "defer"}
# Paper types and their names come from the program (models), never from a second list here.
DOC_TYPES = [t.value for t in DocType]
DOC_KO = {**{t.value: label for t, label in DOC_TYPE_LABELS.items()}, "absent": "저장 안 됨"}
_MANUAL_HEAD = ["담당자", "건 번호", "시작 시각", "종료 시각", "소요 시간(분)"]


def item_order(gold: dict[str, Any] | None = None) -> list[str]:
    """Check item ids in order: from the gold file when one is given, else from the criteria table in use."""
    if gold and gold.get("items"):
        return list(gold["items"])
    from .judge import load_criteria

    return [it["id"] for it in load_criteria()["items"]]


def manual_columns(gold: dict[str, Any] | None = None) -> list[str]:
    """First line of the manual review sheet (docs/eval/수기검토_기록지.csv)."""
    return [*_MANUAL_HEAD, *item_order(gold), "메모"]


def __getattr__(name: str) -> Any:
    # ITEM_ORDER and MANUAL_COLUMNS follow the criteria table in use (read when asked for, not at import)
    if name == "ITEM_ORDER":
        return item_order()
    if name == "MANUAL_COLUMNS":
        return manual_columns()
    raise AttributeError(name)


# Targets of the measurement. Only the first three are measurable on an evaluation set;
# time and inter-reviewer agreement need the reviewer comparison session.
TARGETS = {
    "recall": 0.99,
    "precision": 0.90,
    "evidence_location": 0.99,
    "time_reduction": 0.50,
    "inter_reviewer_agreement": 0.99,
}

OFFLINE_NOTE = "판정 모델 없이(규칙만) 실행"


class EvalError(RuntimeError):
    """A problem the person running the evaluation can fix; the message says how (Korean)."""


def norm_verdict(v: Any) -> str | None:
    """Accept codes (met, mismatch, ...) or Korean labels (충족, 보완 필요, ...)."""
    s = str(v or "").strip()
    if s.lower() in VERDICTS:
        return s.lower()
    return _KO_TO_CODE.get(s.replace(" ", ""))


def _pct(x: float | None) -> str:
    return "—" if x is None else f"{x * 100:.1f}%"


def _ratio(n: int, d: int) -> float | None:
    return None if d == 0 else n / d


# ---------------------------------------------------------------------------
# statistics
# ---------------------------------------------------------------------------

def cohen_kappa(a: list[str], b: list[str]) -> float | None:
    """Cohen's kappa for two raters over the same subjects. None when undefined (no subjects)."""
    n = len(a)
    if n == 0 or n != len(b):
        return None
    po = sum(1 for x, y in zip(a, b) if x == y) / n
    cats = set(a) | set(b)
    pe = sum((a.count(c) / n) * (b.count(c) / n) for c in cats)
    if pe >= 1.0:
        return 1.0 if po >= 1.0 else 0.0
    return (po - pe) / (1 - pe)


def fleiss_kappa(ratings: list[list[str]]) -> float | None:
    """Fleiss' kappa: ratings[i] = the labels all raters gave subject i (same rater count per subject)."""
    if not ratings:
        return None
    n = len(ratings[0])
    if n < 2 or any(len(r) != n for r in ratings):
        return None
    cats = sorted({c for r in ratings for c in r})
    big_n = len(ratings)
    p_i = []
    totals = {c: 0 for c in cats}
    for r in ratings:
        counts = {c: r.count(c) for c in cats}
        for c in cats:
            totals[c] += counts[c]
        p_i.append((sum(v * v for v in counts.values()) - n) / (n * (n - 1)))
    p_bar = sum(p_i) / big_n
    p_e = sum((totals[c] / (big_n * n)) ** 2 for c in cats)
    if p_e >= 1.0:
        return 1.0 if p_bar >= 1.0 else 0.0
    return (p_bar - p_e) / (1 - p_e)


DEFINITE = {"mismatch", "supplement"}


def detection(pairs: Iterable[tuple[str, str]], positive: set[str], gold_positive: set[str] | None = None) -> dict[str, Any]:
    """Problem detection over (gold, predicted) verdict pairs.

    flagged: gold positive = not 충족, predicted positive = 불일치/보완 필요/판단 유보 (`positive=PROBLEM`).
    strict:  definite findings only, gold and predicted positive = 불일치/보완 필요
             (`positive=gold_positive=DEFINITE`); a 판단 유보 answer is neither found nor missed."""
    gold_pos = gold_positive if gold_positive is not None else PROBLEM
    tp = fp = fn = tn = 0
    for g, p in pairs:
        gp, pp = g in gold_pos, p in positive
        if gp and pp:
            tp += 1
        elif pp:
            fp += 1
        elif gp:
            fn += 1
        else:
            tn += 1
    return {"tp": tp, "fp": fp, "fn": fn, "tn": tn, "recall": _ratio(tp, tp + fn), "precision": _ratio(tp, tp + fp)}


# ---------------------------------------------------------------------------
# gold
# ---------------------------------------------------------------------------

def load_gold(set_dir: str | Path) -> dict[str, Any]:
    set_dir = Path(set_dir)
    p = set_dir / "gold.json"
    if not p.exists():
        raise EvalError(f"{p} 가 없습니다. 평가 세트 폴더를 확인하거나 python -m samples.make_eval_set 으로 만드세요.")
    gold = json.loads(p.read_text(encoding="utf-8"))
    for b in gold.get("bundles", []):
        if not (set_dir / b["file"]).exists():
            raise EvalError(f"평가 묶음 {b['file']} 이 {set_dir} 에 없습니다. 평가 세트를 다시 만드세요.")
    return gold


# ---------------------------------------------------------------------------
# running the pipeline
# ---------------------------------------------------------------------------

@dataclass
class _Clock:
    """Per-case timings collected by wrapping pipeline stages (module attributes, restored after)."""

    current: str | None = None
    started: dict[str, float] = field(default_factory=dict)
    parse: dict[str, float] = field(default_factory=dict)
    judge: dict[str, float] = field(default_factory=dict)
    total: dict[str, float] = field(default_factory=dict)
    model_calls: int = 0
    model_ms: list[float] = field(default_factory=list)


@contextlib.contextmanager
def _instrument(clock: _Clock) -> Iterator[None]:
    from . import judge, kordoc_bridge, pipeline, store

    real_create, real_parse, real_refresh, real_run = (store.create_case, kordoc_bridge.parse_many,
                                                       pipeline.refresh_case, judge.run_case)

    def create_case(*a: Any, **k: Any) -> str:
        cid = real_create(*a, **k)
        clock.current = cid
        clock.started[cid] = time.perf_counter()
        return cid

    def parse_many(*a: Any, **k: Any):
        t0 = time.perf_counter()
        try:
            return real_parse(*a, **k)
        finally:
            if clock.current:
                clock.parse[clock.current] = clock.parse.get(clock.current, 0.0) + time.perf_counter() - t0

    def run_case(case_id: str, *a: Any, **k: Any):
        t0 = time.perf_counter()
        try:
            return real_run(case_id, *a, **k)
        finally:
            clock.judge[case_id] = clock.judge.get(case_id, 0.0) + time.perf_counter() - t0

    def refresh_case(case_id: str, *a: Any, **k: Any):
        try:
            return real_refresh(case_id, *a, **k)
        finally:
            if case_id in clock.started:
                clock.total[case_id] = time.perf_counter() - clock.started[case_id]

    store.create_case, kordoc_bridge.parse_many = create_case, parse_many
    pipeline.refresh_case, judge.run_case = refresh_case, run_case
    try:
        yield
    finally:
        store.create_case, kordoc_bridge.parse_many = real_create, real_parse
        pipeline.refresh_case, judge.run_case = real_refresh, real_run


class _OfflineClient:
    """Stands in for the model server in a rules-only run: every model call is «판정 모델 미연결»."""

    def choose_letter(self, *a: Any, **k: Any):
        from . import llm

        raise llm.LLMOffline("판정 모델 미연결", "rules-only evaluation")

    def choose_letter_reusing(self, *a: Any, **k: Any):
        return self.choose_letter(*a, **k)


class _CountingClient:
    def __init__(self, inner: Any, clock: _Clock) -> None:
        self.inner, self.clock = inner, clock

    def choose_letter(self, *a: Any, **k: Any):
        return self._count(self.inner.choose_letter(*a, **k))

    def choose_letter_reusing(self, *a: Any, **k: Any):
        return self._count(self.inner.choose_letter_reusing(*a, **k))

    def _count(self, res: Any) -> Any:
        self.clock.model_calls += 1
        self.clock.model_ms.append(float(res.latency_ms))
        return res

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)


def _case_snapshot(cid: str, clock: _Clock) -> dict[str, Any]:
    from . import store

    case = store.get_case(cid) or {}
    docs = store.list_documents(cid, include_superseded=True)
    judgments = {}
    for j in store.latest_judgments(cid):
        judgments[j["item_id"]] = {
            "verdict": j["verdict"], "method": j.get("method"), "reason": j.get("reason"),
            "probability": j.get("probability"),
            "evidence": [{"doc_type": e.get("doc_type"), "page": e.get("page"), "filename": e.get("filename")}
                         for e in j.get("evidence") or []],
        }
    audit = store.list_audit(cid, limit=500)
    return {
        "case_id": cid,
        "case_no": case.get("case_no") or "",
        "title": case.get("title") or "",
        "documents": [{"filename": d["filename"], "rel_path": d["rel_path"], "doc_type": d["doc_type"],
                       "conf": d["doc_type_conf"], "method": d["doc_type_method"], "parse_ok": bool(d["parse_ok"]),
                       "pages": d["page_count"]} for d in docs],
        "duplicates_skipped": [a["target"] for a in audit if a["action"] == "file.duplicate_skipped"],
        "missing_docs": [m["doc_type"] for m in (case.get("meta") or {}).get("missing_docs", [])],
        "judgments": judgments,
        "item_errors": [a["target"] for a in audit if a["action"] == "judge.item_error"],
        "time": {"total_s": round(clock.total.get(cid, 0.0), 3), "parse_s": round(clock.parse.get(cid, 0.0), 3),
                 "judge_s": round(clock.judge.get(cid, 0.0), 3)},
    }


def run_pipeline(set_dir: str | Path, *, model_url: str | None = None, only: Iterable[str] | None = None,
                 keep_homes: bool = False, progress: Any = None) -> dict[str, Any]:
    """Ingest every bundle of the set into its own temporary data folder. Returns the raw run.

    model_url None = rules only (model items stay 판단 유보 «판정 모델 미연결»). A model URL must be a
    loopback address; the server is checked before the run starts."""
    from . import config, judge, llm, store

    set_dir = Path(set_dir)
    gold = load_gold(set_dir)
    clock = _Clock()
    wanted = set(only or [])
    bundles = [b for b in gold["bundles"] if not wanted or wanted & set(b["cases"])]
    previous = config._settings  # noqa: SLF001 - restored after the run

    if model_url:
        try:
            base = llm.LLMClient(model_url)
        except llm.NonLoopbackURL:
            raise EvalError("판정 모델 주소는 이 PC(127.0.0.1)만 쓸 수 있습니다. 주소를 확인하세요.") from None
        health = base.health()
        if not health.get("ok"):
            raise EvalError(f"판정 모델({model_url})이 응답하지 않습니다. llama-server 를 켠 뒤 다시 실행하세요.")
        client: Any = _CountingClient(base, clock)
    else:
        client = _OfflineClient()

    root = Path(tempfile.mkdtemp(prefix="docassist_eval_"))
    out_cases: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    bundle_times: dict[str, float] = {}
    try:
        with llm.use_client(client), _instrument(clock):
            for i, b in enumerate(bundles):
                if progress:
                    progress(f"[{i + 1}/{len(bundles)}] {b['file']}")
                home = root / f"home_{i:02d}"
                s = config.Settings(home=home, token="eval")
                s.llm_base_url = model_url or "http://127.0.0.1:9/v1"
                config.set_settings(s)
                judge.load_criteria.cache_clear()
                store.init_db()
                from . import pipeline

                t0 = time.perf_counter()
                try:
                    cids = pipeline.ingest([set_dir / b["file"]], b["file"])
                except Exception as e:  # noqa: BLE001 - one broken bundle must not stop the evaluation
                    errors.append({"bundle": b["file"], "kind": type(e).__name__, "detail": str(e)[:300]})
                    continue
                finally:
                    bundle_times[b["file"]] = round(time.perf_counter() - t0, 3)
                for cid in cids:
                    snap = _case_snapshot(cid, clock)
                    snap["bundle"] = b["file"]
                    out_cases.append(snap)
    finally:
        config._settings = previous  # noqa: SLF001
        judge.load_criteria.cache_clear()
        if not keep_homes:
            import shutil

            shutil.rmtree(root, ignore_errors=True)
    return {
        "set": gold.get("set"),
        "fictional": bool(gold.get("fictional")),
        "mode": "model" if model_url else "rules",
        "model_url": model_url,
        "cases": out_cases,
        "errors": errors,
        "bundle_times": bundle_times,
        "model_calls": clock.model_calls,
        "model_ms": [round(x, 1) for x in clock.model_ms],
        "homes": str(root) if keep_homes else None,
    }


# ---------------------------------------------------------------------------
# scoring
# ---------------------------------------------------------------------------

def _confusion(pairs: list[tuple[str, str]], labels: list[str]) -> dict[str, dict[str, int]]:
    m = {g: {p: 0 for p in labels} for g in labels}
    for g, p in pairs:
        m.setdefault(g, {x: 0 for x in labels})
        m[g][p] = m[g].get(p, 0) + 1
    return m


def _verdict_block(rows: list[dict[str, Any]]) -> dict[str, Any]:
    pairs = [(r["gold"], r["pred"]) for r in rows]
    n = len(pairs)
    exact = sum(1 for g, p in pairs if g == p)
    return {
        "n": n,
        "exact": exact,
        "exact_rate": _ratio(exact, n),
        "confusion": _confusion(pairs, VERDICTS + ["absent"]),
        "flagged": detection(pairs, PROBLEM),
        "strict": detection(pairs, DEFINITE, DEFINITE),
        "defer": sum(1 for _, p in pairs if p == "defer"),
        "defer_rate": _ratio(sum(1 for _, p in pairs if p == "defer"), n),
    }


def score(gold: dict[str, Any], run: dict[str, Any]) -> dict[str, Any]:
    """Compare a raw run with the gold answers. Pure function (no pipeline, no store)."""
    by_no: dict[str, list[dict[str, Any]]] = {}
    for c in run["cases"]:
        by_no.setdefault(c["case_no"], []).append(c)
    unmatched_pred = [c["case_no"] or c["title"] for c in run["cases"]
                      if c["case_no"] not in {g["case_no"] for g in gold["cases"]}]
    doc_pairs: list[tuple[str, str]] = []
    doc_rows: list[dict[str, Any]] = []
    unexpected: list[dict[str, Any]] = []
    miss_tp = miss_fp = miss_fn = 0
    miss_rows: list[dict[str, Any]] = []
    item_rows: list[dict[str, Any]] = []
    ev_rows: list[dict[str, Any]] = []
    grouping: list[dict[str, Any]] = []
    for g in gold["cases"]:
        preds = by_no.get(g["case_no"], [])
        if len(preds) != 1:
            grouping.append({"case_no": g["case_no"], "found": len(preds)})
        pred = preds[0] if preds else None
        # documents
        alias = {d["file"]: d["same_as"] for d in g.get("duplicates", [])}
        stored: dict[str, list[str]] = {}
        for d in (pred or {}).get("documents", []):
            stored.setdefault(alias.get(d["filename"], d["filename"]), []).append(d["doc_type"])
        for fname, gt in g["documents"].items():
            got = stored.pop(fname, None)
            pt = got[0] if got else "absent"
            doc_pairs.append((gt, pt))
            doc_rows.append({"case_no": g["case_no"], "file": fname, "gold": gt, "pred": pt})
            if got and len(got) > 1:
                unexpected.append({"case_no": g["case_no"], "file": fname, "why": "duplicate_stored"})
        for fname, types in stored.items():
            unexpected.append({"case_no": g["case_no"], "file": fname, "why": "not_in_gold", "pred": types[0]})
        # missing documents
        gm, pm = set(g.get("missing_docs", [])), set((pred or {}).get("missing_docs", []))
        if pred is None:
            pm = set()
        miss_tp += len(gm & pm)
        miss_fp += len(pm - gm)
        miss_fn += len(gm - pm)
        if gm != pm:
            miss_rows.append({"case_no": g["case_no"], "gold": sorted(gm), "pred": sorted(pm)})
        # verdicts
        js = (pred or {}).get("judgments", {})
        for item, spec in g["items"].items():
            j = js.get(item)
            item_rows.append({
                "case_no": g["case_no"], "item": item, "gold": spec["verdict"], "tag": spec.get("tag", ""),
                "model": bool(spec.get("model")), "pred": j["verdict"] if j else "absent",
                "method": (j or {}).get("method"), "reason": (j or {}).get("reason", ""),
            })
        # evidence
        for item, locs in (g.get("evidence") or {}).items():
            want = {(x["doc_type"], int(x["page"])) for x in locs}
            cites = [(e.get("doc_type"), int(e.get("page") or 0)) for e in (js.get(item) or {}).get("evidence", [])]
            ev_rows.append({
                "case_no": g["case_no"], "item": item, "want": sorted(want), "got": cites[:3],
                "model": bool(g["items"].get(item, {}).get("model")),
                "top1": bool(cites) and cites[0] in want, "top3": any(c in want for c in cites[:3]),
            })
    doc_ok = sum(1 for gt, pt in doc_pairs if gt == pt)
    rule_rows = [r for r in item_rows if not r["model"]]
    model_rows = [r for r in item_rows if r["model"]]
    times = [c["time"]["total_s"] for c in run["cases"] if c["time"]["total_s"]]
    judge_times = [c["time"]["judge_s"] for c in run["cases"] if c["time"]["judge_s"]]
    evid = {
        "n": len(ev_rows),
        "top1": sum(1 for r in ev_rows if r["top1"]),
        "top3": sum(1 for r in ev_rows if r["top3"]),
    }
    evid["top1_rate"] = _ratio(evid["top1"], evid["n"])
    evid["top3_rate"] = _ratio(evid["top3"], evid["n"])
    failures = list(run.get("errors", []))
    for c in run["cases"]:
        for d in c["documents"]:
            if not d["parse_ok"]:
                failures.append({"case_no": c["case_no"], "file": d["filename"], "kind": "parse_failed"})
        for item in c.get("item_errors", []):
            failures.append({"case_no": c["case_no"], "item": item, "kind": "item_error"})
    return {
        "doc_types": {
            "n": len(doc_pairs), "correct": doc_ok, "accuracy": _ratio(doc_ok, len(doc_pairs)),
            "confusion": _confusion(doc_pairs, DOC_TYPES + ["absent"]),
            "errors": [r for r in doc_rows if r["gold"] != r["pred"]],
            "unexpected": unexpected,
        },
        "grouping": {"cases_gold": len(gold["cases"]), "cases_found": len(run["cases"]),
                     "problems": grouping, "unmatched_pred": unmatched_pred},
        "missing_docs": {"tp": miss_tp, "fp": miss_fp, "fn": miss_fn,
                         "precision": _ratio(miss_tp, miss_tp + miss_fp), "recall": _ratio(miss_tp, miss_tp + miss_fn),
                         "errors": miss_rows},
        "verdicts": {"all": _verdict_block(item_rows), "rule": _verdict_block(rule_rows),
                     "model": _verdict_block(model_rows)},
        "misses": [r for r in item_rows if r["gold"] != r["pred"]],
        "items": item_rows,
        "evidence": {**evid, "misses": [r for r in ev_rows if not r["top1"]], "rows": ev_rows},
        "time": {
            "cases": len(times),
            "median_s": round(statistics.median(times), 2) if times else None,
            "mean_s": round(statistics.mean(times), 2) if times else None,
            "max_s": round(max(times), 2) if times else None,
            "judge_median_s": round(statistics.median(judge_times), 3) if judge_times else None,
            "model_calls": run.get("model_calls", 0),
            "model_ms_median": round(statistics.median(run["model_ms"]), 1) if run.get("model_ms") else None,
            "per_case": [{"case_no": c["case_no"], **c["time"]} for c in run["cases"]],
        },
        "failures": failures,
    }


# ---------------------------------------------------------------------------
# external baseline (the verdicts of another tool): CSV case_no,item_id,verdict
# ---------------------------------------------------------------------------

def read_baseline(path: str | Path) -> dict[tuple[str, str], str]:
    p = Path(path)
    if not p.exists():
        raise EvalError(f"기준점 파일 {p} 이 없습니다. 경로를 확인하세요.")
    text = _read_text(p)
    out: dict[tuple[str, str], str] = {}
    reader = csv.DictReader(io.StringIO(text))
    need = {"case_no", "item_id", "verdict"}
    if not reader.fieldnames or not need <= {f.strip() for f in reader.fieldnames}:
        raise EvalError("기준점 CSV 첫 줄은 case_no,item_id,verdict 이어야 합니다. 열 이름을 고친 뒤 다시 실행하세요.")
    for row in reader:
        row = {k.strip(): (v or "").strip() for k, v in row.items() if k}
        v = norm_verdict(row.get("verdict"))
        if row.get("case_no") and row.get("item_id") and v:
            out[(row["case_no"], row["item_id"])] = v
    if not out:
        raise EvalError("기준점 CSV 에서 읽을 판정이 없습니다. verdict 칸에 충족·불일치·보완 필요·판단 유보 중 하나를 적으세요.")
    return out


def compare_baseline(result_items: list[dict[str, Any]], baseline: dict[tuple[str, str], str]) -> dict[str, Any]:
    """Agreement and Cohen's kappa between this run's predictions and an external baseline."""
    ours = {(r["case_no"], r["item"]): r["pred"] for r in result_items}
    gold = {(r["case_no"], r["item"]): r["gold"] for r in result_items}
    keys = sorted(k for k in baseline if k in ours)
    a = [ours[k] for k in keys]
    b = [baseline[k] for k in keys]
    agree = sum(1 for x, y in zip(a, b) if x == y)
    with_gold = [k for k in keys if k in gold]
    return {
        "n": len(keys),
        "baseline_rows": len(baseline),
        "agreement": _ratio(agree, len(keys)),
        "kappa": cohen_kappa(a, b),
        "confusion": _confusion(list(zip(a, b)), VERDICTS + ["absent"]),
        "baseline_vs_gold": _ratio(sum(1 for k in with_gold if baseline[k] == gold[k]), len(with_gold)),
        "ours_vs_gold": _ratio(sum(1 for k in with_gold if ours[k] == gold[k]), len(with_gold)),
        "disagreements": [{"case_no": k[0], "item": k[1], "ours": ours[k], "baseline": baseline[k]}
                          for k in keys if ours[k] != baseline[k]],
    }


# ---------------------------------------------------------------------------
# reports
# ---------------------------------------------------------------------------

def _machine() -> str:
    return f"{platform.system()} {platform.release()} · {platform.processor() or platform.machine()}"


def evaluate(set_dir: str | Path, *, model_url: str | None = None, label: str = "", hardware: str = "",
             baseline: str | Path | None = None, only: Iterable[str] | None = None, progress: Any = None,
             model_info: dict[str, Any] | None = None) -> dict[str, Any]:
    """Run + score (+ baseline comparison). Returns the full result (JSON-serialisable).
    `model_info`: what identifies the measured model (file hash, size, server build), stored as given."""
    from .judge import load_criteria

    gold = load_gold(set_dir)
    if only:
        gold = {**gold, "cases": [c for c in gold["cases"] if c["case_no"] in set(only)]}
    t0 = time.perf_counter()
    run = run_pipeline(set_dir, model_url=model_url, only=only, progress=progress)
    crit = load_criteria()
    result = {
        "label": label or ("model" if model_url else "rules"),
        "created": datetime.now().isoformat(timespec="seconds"),
        "app_version": __version__,
        "criteria": {"id": crit.get("id"), "version": crit.get("version"), "title": crit.get("title"),
                     "example": bool(crit.get("example"))},
        "items": item_order(gold),
        "model_items": list(gold.get("model_items") or []),
        "model": dict(model_info) if model_info and model_url else None,
        "set": gold.get("set"),
        "fictional": bool(gold.get("fictional")),
        "cases_in_set": len(gold["cases"]),
        "bundles_in_set": len(gold["bundles"]),
        "mode": run["mode"],
        "model_url": model_url,
        "hardware": hardware or _machine(),
        "wall_s": round(time.perf_counter() - t0, 1),
        "metrics": score(gold, run),
        "run": run,
    }
    if baseline:
        result["baseline"] = {"file": str(baseline), **compare_baseline(result["metrics"]["items"], read_baseline(baseline))}
    return result


def _model_items_ko(result: dict[str, Any]) -> str:
    return "·".join(result.get("model_items") or []) or "모델 항목"


def _model_ko(result: dict[str, Any]) -> str:
    """How the report names the measured model: a neutral name plus what identifies the file."""
    info = result.get("model") or {}
    parts = [str(info.get("name") or "로컬 판정 모델")]
    if info.get("sha256"):
        parts.append(f"파일 SHA-256 {str(info['sha256'])[:16]}…")
    if info.get("bytes"):
        parts.append(f"{int(info['bytes']):,}바이트")
    if info.get("server_build"):
        parts.append(f"llama-server {info['server_build']}")
    return " · ".join(parts)


def _mode_ko(result: dict[str, Any]) -> str:
    if result["mode"] == "rules":
        return OFFLINE_NOTE + f" · 모델 항목({_model_items_ko(result)})은 판단 유보로 남음"
    return f"로컬 판정 모델 사용({result.get('model_url')}) · {_model_ko(result)}"


def _table_ko(result: dict[str, Any]) -> str:
    c = result.get("criteria") or {}
    mark = " · 예시 기준(가상)" if c.get("example") else ""
    return f"{c.get('id')} {c.get('version')}{mark}"


def _caveat(result: dict[str, Any]) -> str:
    if result.get("fictional"):
        return ("> 가상 사례로 만든 평가 세트의 결과입니다. 실제 서류로 검증한 결과가 아닙니다. "
                f"**가상 평가 세트 {result['cases_in_set']}건({result['bundles_in_set']}개 묶음)**으로 측정했고, "
                "정답은 사례를 만들 때 정한 설계서입니다.")
    return f"> 평가 세트 {result['cases_in_set']}건으로 측정했습니다. 기준표: {_table_ko(result)}."


def _detect_cell(d: dict[str, Any], key: str) -> str:
    return f"{_pct(d[key])} ({d['tp']}/{d['tp'] + (d['fn'] if key == 'recall' else d['fp'])})"


def _headline(result: dict[str, Any]) -> dict[str, Any]:
    m = result["metrics"]["verdicts"]
    return m["rule"] if result["mode"] == "rules" else m["all"]


def report_md(result: dict[str, Any], before: dict[str, Any] | None = None) -> str:
    """Korean markdown report: plan targets next to measured values, then the details."""
    m = result["metrics"]
    v = _headline(result)
    order = result.get("items") or item_order()
    scope = "규칙 판정 항목(모델 항목 제외)" if result["mode"] == "rules" else f"확인항목 전체({len(order)}항목)"
    lines = [
        f"# 서류 검토 보조 검증 결과 · {result['label']}",
        "",
        _caveat(result),
        "",
        f"- 측정 일시: {result['created']} · 프로그램 {result['app_version']} · 기준표 {_table_ko(result)}",
        f"- 판정 방식: {_mode_ko(result)}",
        f"- 측정 PC: {result['hardware']}",
        f"- 지표 범위: 판정 지표는 {scope}, {v['n']}개 판정 기준",
        "",
        "## 목표와 측정값",
        "",
        "| 지표 | 목표 | 측정값 | 비고 |",
        "| --- | --- | --- | --- |",
        f"| 재현율(문제 항목을 놓치지 않음) | 99% 이상 | {_detect_cell(v['flagged'], 'recall')} | 판단 유보도 «표시됨»으로 셈. "
        f"엄격 기준(정답·예측 모두 불일치·보완 필요만 셈) {_detect_cell(v['strict'], 'recall')} |",
        f"| 정밀도(표시한 문제가 실제 문제) | 90% 이상 | {_detect_cell(v['flagged'], 'precision')} | "
        f"엄격 기준 {_detect_cell(v['strict'], 'precision')} |",
        f"| 근거 위치 정확성 | 99% 이상 | 첫 근거 {_pct(m['evidence']['top1_rate'])} ({m['evidence']['top1']}/{m['evidence']['n']}) | "
        f"상위 3개 안 {_pct(m['evidence']['top3_rate'])} ({m['evidence']['top3']}/{m['evidence']['n']}) · 정답 서류 종류+쪽 기준 |",
        "| 작성·검토 시간 중앙값 단축 | 50% 이상 | 이 측정에서는 재지 않음 | 담당자 비교평가에서 측정(`tools/evaluate.py reviewers`) |",
        "| 검토자 간 필수 판정 일치도 | 99% 이상 | 이 측정에서는 재지 않음 | 담당자 비교평가에서 측정 |",
        "",
        "## 추가 점검",
        "",
        "| 점검 | 측정값 |",
        "| --- | --- |",
        f"| 판정 정확히 일치 | {_pct(v['exact_rate'])} ({v['exact']}/{v['n']}) |",
        f"| 서류 종류 자동 분류 정확도 | {_pct(m['doc_types']['accuracy'])} ({m['doc_types']['correct']}/{m['doc_types']['n']}) |",
        f"| 빠진 서류 찾기 | 정밀도 {_pct(m['missing_docs']['precision'])} · 재현율 {_pct(m['missing_docs']['recall'])} "
        f"(맞음 {m['missing_docs']['tp']} · 잘못 표시 {m['missing_docs']['fp']} · 놓침 {m['missing_docs']['fn']}) |",
        f"| 판단 유보 비율 | {_pct(v['defer_rate'])} ({v['defer']}/{v['n']}) |",
        f"| 건 나누기 | 정답 {m['grouping']['cases_gold']}건 · 찾은 건 {m['grouping']['cases_found']}건 · 문제 {len(m['grouping']['problems'])}건 |",
        f"| 건당 처리 시간(읽기+분류+추출+색인+판정) | 중앙값 {m['time']['median_s']}초 · 평균 {m['time']['mean_s']}초 · 최대 {m['time']['max_s']}초 |",
        f"| 처리 실패 | {len(m['failures'])}건 |",
    ]
    if result["mode"] == "model":
        mv = m["verdicts"]["model"]
        lines.append(f"| 모델 항목만 정확히 일치 | {_pct(mv['exact_rate'])} ({mv['exact']}/{mv['n']}) · 모델 호출 "
                     f"{m['time']['model_calls']}회 · 호출 중앙값 {m['time']['model_ms_median']}ms |")
        rv = m["verdicts"]["rule"]
        lines.append(f"| 규칙 항목만 정확히 일치 | {_pct(rv['exact_rate'])} ({rv['exact']}/{rv['n']}) |")
    else:
        mv = m["verdicts"]["model"]
        lines.append(f"| 모델 항목(참고) | {mv['n']}개 모두 모델 없이 실행 · 판단 유보 {mv['defer']}개 |")
    if before:
        lines += ["", "## 첫 실행과 비교", ""] + _before_after(before, result)
    lines += ["", "## 판정 혼동표(정답 × 예측)", ""] + _confusion_md(v["confusion"], VERDICTS, VERDICT_KO)
    lines += ["", "## 틀린 판정", ""]
    misses = m["misses"] if result["mode"] == "model" else [r for r in m["misses"] if not r["model"]]
    if misses:
        lines += ["| 건 | 항목 | 정답 | 예측 | 정답 근거 | 판정 사유 |", "| --- | --- | --- | --- | --- | --- |"]
        for r in misses:
            lines.append(f"| {r['case_no']} | {r['item']} | {VERDICT_KO[r['gold']]} | {VERDICT_KO.get(r['pred'], r['pred'])} | "
                         f"{r['tag']} | {_cell(r['reason'])} |")
    else:
        lines.append("없음.")
    lines += ["", "## 근거 위치가 어긋난 항목", ""]
    if m["evidence"]["misses"]:
        lines += ["| 건 | 항목 | 정답 위치 | 시스템 근거(상위 3) |", "| --- | --- | --- | --- |"]
        for r in m["evidence"]["misses"]:
            lines.append(f"| {r['case_no']} | {r['item']} | {_locs(r['want'])} | {_locs(r['got']) or '근거 없음'} |")
    else:
        lines.append("없음.")
    lines += ["", "## 서류 종류", ""]
    errs = m["doc_types"]["errors"] + [{"case_no": u["case_no"], "file": u["file"], "gold": "—", "pred": u.get("pred", "중복 저장")}
                                       for u in m["doc_types"]["unexpected"]]
    if errs:
        lines += ["| 건 | 파일 | 정답 | 예측 |", "| --- | --- | --- | --- |"]
        for r in errs:
            lines.append(f"| {r['case_no']} | {r['file']} | {DOC_KO.get(r['gold'], r['gold'])} | {DOC_KO.get(r['pred'], r['pred'])} |")
    else:
        lines.append(f"{m['doc_types']['n']}개 서류 모두 맞게 분류했습니다.")
    if m["missing_docs"]["errors"]:
        lines += ["", "빠진 서류가 정답과 다른 건:", ""]
        for r in m["missing_docs"]["errors"]:
            lines.append(f"- {r['case_no']}: 정답 {', '.join(DOC_KO[x] for x in r['gold']) or '없음'} · "
                         f"예측 {', '.join(DOC_KO.get(x, x) for x in r['pred']) or '없음'}")
    lines += ["", "## 항목별 정확히 일치", "", "| 항목 | 일치 | 판단 유보 |", "| --- | --- | --- |"]
    for item in order:
        rows = [r for r in m["items"] if r["item"] == item]
        if not rows:
            continue
        ok = sum(1 for r in rows if r["gold"] == r["pred"])
        dfr = sum(1 for r in rows if r["pred"] == "defer")
        lines.append(f"| {item} | {ok}/{len(rows)} | {dfr} |")
    lines += ["", "## 건별 처리 시간(초)", "", "| 건 | 전체 | 문서 읽기 | 판정 |", "| --- | --- | --- | --- |"]
    for t in m["time"]["per_case"]:
        lines.append(f"| {t['case_no']} | {t['total_s']} | {t['parse_s']} | {t['judge_s']} |")
    if m["failures"]:
        lines += ["", "## 처리 실패", ""]
        for f in m["failures"]:
            what = f.get("file") or f.get("item") or f.get("bundle")
            lines.append(f"- {f.get('case_no', '')} {what}: {_FAIL_KO.get(f['kind'], '처리하지 못함')}")
    if result.get("baseline"):
        lines += ["", "## 외부 기준점 비교", ""] + _baseline_md(result["baseline"])
    lines += ["", "---", "", "정의와 다시 재는 방법: `docs/EVALUATION.md`."]
    return "\n".join(lines) + "\n"


_FAIL_KO = {"parse_failed": "문서를 읽지 못함", "item_error": "항목 판정 중 오류(판단 유보로 처리)"}


def _cell(s: str) -> str:
    return (s or "").replace("|", "/").replace("\n", " ")


def _locs(locs: Iterable[Any]) -> str:
    return ", ".join(f"{DOC_KO.get(dt, dt or '?')} {p}쪽" for dt, p in locs)


def _confusion_md(conf: dict[str, dict[str, int]], labels: list[str], names: dict[str, str]) -> list[str]:
    cols = labels + (["absent"] if any(conf.get(g, {}).get("absent") for g in conf) else [])
    out = ["| 정답 \\ 예측 | " + " | ".join(names.get(c, c) for c in cols) + " |",
           "| --- | " + " | ".join("---" for _ in cols) + " |"]
    for g in labels:
        row = conf.get(g, {})
        out.append(f"| {names.get(g, g)} | " + " | ".join(str(row.get(c, 0)) for c in cols) + " |")
    return out


def _before_after(before: dict[str, Any], after: dict[str, Any]) -> list[str]:
    def vals(r: dict[str, Any]) -> dict[str, str]:
        m = r["metrics"]
        v = _headline(r)
        return {
            "재현율(유보=표시됨)": _pct(v["flagged"]["recall"]), "재현율(엄격)": _pct(v["strict"]["recall"]),
            "정밀도(유보=표시됨)": _pct(v["flagged"]["precision"]), "정밀도(엄격)": _pct(v["strict"]["precision"]),
            "판정 정확히 일치": _pct(v["exact_rate"]), "판단 유보 비율": _pct(v["defer_rate"]),
            "근거 위치(첫 근거)": _pct(m["evidence"]["top1_rate"]), "근거 위치(상위 3)": _pct(m["evidence"]["top3_rate"]),
            "서류 종류 정확도": _pct(m["doc_types"]["accuracy"]),
            "빠진 서류 재현율": _pct(m["missing_docs"]["recall"]), "건당 시간 중앙값": f"{m['time']['median_s']}초",
        }

    a, b = vals(before), vals(after)
    out = [f"| 지표 | 첫 실행({before['label']}, {before['created'][:10]}) | 이번({after['label']}) |", "| --- | --- | --- |"]
    out += [f"| {k} | {a[k]} | {b[k]} |" for k in a]
    return out


def _baseline_md(b: dict[str, Any]) -> list[str]:
    lines = [
        f"- 파일: {b['file']} · 비교한 판정 {b['n']}개(기준점 {b['baseline_rows']}개 중)",
        f"- 일치율 {_pct(b['agreement'])} · 코헨 카파 {'—' if b['kappa'] is None else format(b['kappa'], '.3f')}",
        f"- 정답과 일치: 이 도구 {_pct(b['ours_vs_gold'])} · 기준점 {_pct(b['baseline_vs_gold'])}",
    ]
    if b["disagreements"]:
        lines += ["", "| 건 | 항목 | 이 도구 | 기준점 |", "| --- | --- | --- | --- |"]
        lines += [f"| {d['case_no']} | {d['item']} | {VERDICT_KO.get(d['ours'], d['ours'])} | "
                  f"{VERDICT_KO.get(d['baseline'], d['baseline'])} |" for d in b["disagreements"]]
    return lines


def summary_md(results: list[dict[str, Any]], title: str = "검증 요약") -> str:
    """Several runs side by side (e.g. rules only / GPU / CPU, first / final). Korean markdown."""
    if not results:
        return f"# {title}\n\n실행 결과가 없습니다.\n"
    lines = [f"# {title}", "", _caveat(results[0]), "",
             "| 실행 | 판정 방식 | 재현율(유보=표시됨) | 재현율(엄격) | 정밀도(유보=표시됨) | 정밀도(엄격) | 정확히 일치 | "
             "판단 유보 | 근거 위치(첫 근거) | 서류 종류 | 건당 시간 중앙값·최대 |",
             "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    for r in results:
        m, v = r["metrics"], _headline(r)
        mode = "규칙만(모델 항목 제외)" if r["mode"] == "rules" else f"로컬 모델({len(r.get('items') or item_order())}항목)"
        lines.append(
            f"| {r['label']} | {mode} | {_pct(v['flagged']['recall'])} | {_pct(v['strict']['recall'])} | "
            f"{_pct(v['flagged']['precision'])} | {_pct(v['strict']['precision'])} | {_pct(v['exact_rate'])} | "
            f"{_pct(v['defer_rate'])} | {_pct(m['evidence']['top1_rate'])} | {_pct(m['doc_types']['accuracy'])} | "
            f"{m['time']['median_s']}초 · {m['time']['max_s']}초 |")
    lines += ["", "## 측정 PC와 건당 처리 시간", "", "| 실행 | 측정 PC | 건당 중앙값 | 평균 | 최대 | 모델 호출 중앙값 |",
              "| --- | --- | --- | --- | --- | --- |"]
    for r in results:
        t = r["metrics"]["time"]
        lines.append(f"| {r['label']} | {_cell(r['hardware'])} | {t['median_s']}초 | {t['mean_s']}초 | {t['max_s']}초 | "
                     f"{'—' if t['model_ms_median'] is None else str(t['model_ms_median']) + 'ms'} |")
    lines += ["", "건당 시간은 압축 풀기 뒤 한 건의 문서 읽기·분류·추출·색인·판정을 모두 더한 값입니다. "
              "같은 PC에서 다른 작업이 함께 돌면 늘어납니다.", "",
              "실행별 자세한 결과는 같은 폴더의 `검증결과_<실행>.md`, 정의는 `docs/EVALUATION.md`에 있습니다."]
    return "\n".join(lines) + "\n"


def write_outputs(result: dict[str, Any], out_dir: str | Path, before: dict[str, Any] | None = None,
                  keep_run: bool = False) -> tuple[Path, Path]:
    """result_<label>.json (metrics; the raw per-case run only with keep_run) and the Korean report."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    stem = _safe(result["label"])
    jp = out / f"result_{stem}.json"
    data = result if keep_run else {k: v for k, v in result.items() if k != "run"}
    jp.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")  # machine output
    mp = out / f"검증결과_{stem}.md"
    mp.write_text(report_md(result, before), encoding="utf-8")
    return jp, mp


def _safe(s: str) -> str:
    import re

    return re.sub(r"[^\w\-.가-힣]+", "_", s).strip("_") or "run"


# ---------------------------------------------------------------------------
# reviewer comparison (담당자 비교평가)
# ---------------------------------------------------------------------------

def _read_text(p: Path) -> str:
    raw = p.read_bytes()
    for enc in ("utf-8-sig", "cp949"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    raise EvalError(f"{p.name} 의 글자를 읽지 못했습니다. 엑셀에서 «CSV UTF-8» 형식으로 다시 저장하세요.")


def load_export(path: str | Path) -> dict[str, Any]:
    p = Path(path)
    try:
        data = json.loads(_read_text(p))
    except (OSError, json.JSONDecodeError):
        raise EvalError(f"{p.name} 을 읽지 못했습니다. 프로그램의 «비교평가 기록 내보내기»로 받은 파일인지 확인하세요.") from None
    if data.get("kind") != "docassist-review-log":
        raise EvalError(f"{p.name} 은 비교평가 기록 파일이 아닙니다. «비교평가 기록 내보내기»로 다시 받으세요.")
    return data


def _minutes_between(a: str, b: str) -> float | None:
    for fmt in ("%H:%M", "%H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S"):
        try:
            ta, tb = datetime.strptime(a.strip(), fmt), datetime.strptime(b.strip(), fmt)
        except ValueError:
            continue
        return (tb - ta).total_seconds() / 60
    return None


def load_manual(path: str | Path) -> list[dict[str, Any]]:
    """Rows of the manual review sheet: {reviewer, case_no, minutes, verdicts{item: code}}."""
    p = Path(path)
    if not p.exists():
        raise EvalError(f"수기 검토 기록지 {p} 가 없습니다. 경로를 확인하세요.")
    reader = csv.DictReader(io.StringIO(_read_text(p)))
    cols = [c.strip() for c in reader.fieldnames or []]
    if "담당자" not in cols or "건 번호" not in cols:
        raise EvalError("수기 검토 기록지 첫 줄이 양식과 다릅니다. docs/eval/수기검토_기록지.csv 의 첫 줄을 그대로 쓰세요.")
    rows = []
    for raw in reader:
        r = {(k or "").strip(): (v or "").strip() for k, v in raw.items()}
        if not r.get("담당자") or not r.get("건 번호"):
            continue
        minutes: float | None = None
        if r.get("소요 시간(분)"):
            try:
                minutes = float(r["소요 시간(분)"].replace(",", "."))
            except ValueError:
                minutes = None
        if minutes is None and r.get("시작 시각") and r.get("종료 시각"):
            minutes = _minutes_between(r["시작 시각"], r["종료 시각"])
        verdicts = {i: norm_verdict(r.get(i)) for i in item_order() if norm_verdict(r.get(i))}
        rows.append({"reviewer": r["담당자"], "case_no": r["건 번호"], "minutes": minutes, "verdicts": verdicts})
    return rows


def _agreement(raters: dict[str, dict[tuple[str, str], str]]) -> dict[str, Any]:
    names = sorted(raters)
    pairs = []
    for a, b in itertools.combinations(names, 2):
        keys = sorted(set(raters[a]) & set(raters[b]))
        same = sum(1 for k in keys if raters[a][k] == raters[b][k])
        pairs.append({"a": a, "b": b, "n": len(keys), "agreement": _ratio(same, len(keys)),
                      "kappa": cohen_kappa([raters[a][k] for k in keys], [raters[b][k] for k in keys])})
    # In a crossover session each case is judged with the tool by a subset of the reviewers, so Fleiss'
    # kappa uses the subjects judged by the most common number (>= 3) of reviewers, whoever they were.
    by_key: dict[tuple[str, str], list[str]] = {}
    for n in names:
        for k, v in raters[n].items():
            by_key.setdefault(k, []).append(v)
    shared = {k: vs for k, vs in by_key.items() if len(vs) >= 2}
    counts = statistics.multimode([len(vs) for vs in shared.values() if len(vs) >= 3]) if shared else []
    m = max(counts) if counts else 0
    fleiss = fleiss_kappa([vs for vs in shared.values() if len(vs) == m]) if m >= 3 else None
    all_same = sum(1 for vs in shared.values() if len(set(vs)) == 1)
    weights = [p["n"] for p in pairs if p["agreement"] is not None]
    mean_pair = (sum(p["agreement"] * p["n"] for p in pairs if p["agreement"] is not None) / sum(weights)
                 if weights and sum(weights) else None)
    return {"raters": names, "pairs": pairs, "pairwise_mean": mean_pair, "fleiss_kappa": fleiss,
            "fleiss_raters": m or None, "fleiss_subjects": sum(1 for vs in shared.values() if len(vs) == m) if m else 0,
            "common_items": len(shared), "all_agree": _ratio(all_same, len(shared))}


def analyse_reviewers(exports: list[dict[str, Any]], manual: list[dict[str, Any]] | None = None,
                      gold: dict[str, Any] | None = None) -> dict[str, Any]:
    gold_map = {}
    if gold:
        gold_map = {(c["case_no"], i): s["verdict"] for c in gold["cases"] for i, s in c["items"].items()}
    tool: dict[str, dict[tuple[str, str], str]] = {}
    ai: dict[tuple[str, str], str] = {}
    tool_minutes: list[float] = []
    per_reviewer_minutes: dict[str, list[float]] = {}
    overrides = 0
    for e in exports:
        name = e.get("reviewer") or "이름 없음"
        base, n = name, 2
        while name in tool:
            name, n = f"{base}({n})", n + 1
        tool[name] = {}
        for c in e.get("cases", []):
            if c.get("practice"):  # a practice case (first-use card) never counts in a comparison
                continue
            for it in c.get("items", []):
                fv = norm_verdict(it.get("final_verdict"))
                if fv:
                    tool[name][(c["case_no"], it["item_id"])] = fv
                av = norm_verdict(it.get("ai_verdict"))
                if av:
                    ai.setdefault((c["case_no"], it["item_id"]), av)
            overrides += int(c.get("override_count") or 0)
            if c.get("active_seconds"):
                mins = float(c["active_seconds"]) / 60
                tool_minutes.append(mins)
                per_reviewer_minutes.setdefault(name, []).append(mins)
    manual = manual or []
    hand: dict[str, dict[tuple[str, str], str]] = {}
    manual_minutes = [r["minutes"] for r in manual if r["minutes"]]
    for r in manual:
        for item, v in r["verdicts"].items():
            hand.setdefault(r["reviewer"], {})[(r["case_no"], item)] = v

    def vs_gold(m: dict[tuple[str, str], str]) -> float | None:
        keys = [k for k in m if k in gold_map]
        return _ratio(sum(1 for k in keys if m[k] == gold_map[k]), len(keys)) if gold_map else None

    tool_med = statistics.median(tool_minutes) if tool_minutes else None
    man_med = statistics.median(manual_minutes) if manual_minutes else None
    reduction = (1 - tool_med / man_med) if tool_med is not None and man_med else None
    return {
        "reviewers": sorted(tool),
        "exports": len(exports),
        "tool_agreement": _agreement(tool) if len(tool) >= 2 else None,
        "manual_agreement": _agreement(hand) if len(hand) >= 2 else None,
        "gold": {"tool": {n: vs_gold(m) for n, m in tool.items()},
                 "manual": {n: vs_gold(m) for n, m in hand.items()},
                 "ai": vs_gold(ai)} if gold_map else None,
        "time": {"tool_median_min": None if tool_med is None else round(tool_med, 2),
                 "manual_median_min": None if man_med is None else round(man_med, 2),
                 "reduction": reduction, "tool_cases": len(tool_minutes), "manual_cases": len(manual_minutes),
                 "per_reviewer_median_min": {n: round(statistics.median(v), 2) for n, v in per_reviewer_minutes.items()}},
        "overrides": overrides,
    }


def reviewers_md(r: dict[str, Any], fictional: bool = True) -> str:
    t = r["time"]
    ta = r["tool_agreement"]
    lines = [
        "# 담당자 비교평가 결과",
        "",
        ("> 가상 평가 세트로 진행한 경우 이 결과는 진행 연습입니다. 실제 사례로 다시 진행한 결과만 검증 결과로 씁니다."
         if fictional else "> 실제 평가 세트로 진행한 결과입니다."),
        "",
        f"- 도구를 쓴 담당자: {', '.join(r['reviewers']) or '없음'} · 내보내기 파일 {r['exports']}개 · 판정 수정 {r['overrides']}건",
        "",
        "## 목표와 측정값",
        "",
        "| 지표 | 목표 | 측정값 | 비고 |",
        "| --- | --- | --- | --- |",
        f"| 작성·검토 시간 중앙값 단축 | 50% 이상 | {_pct(t['reduction'])} | 도구 {t['tool_median_min'] or '—'}분"
        f"({t['tool_cases']}건) · 수기 {t['manual_median_min'] or '—'}분({t['manual_cases']}건) |",
        f"| 검토자 간 필수 판정 일치도 | 99% 이상 | {_pct(ta['pairwise_mean']) if ta else '담당자 2명 이상 필요'} | "
        + (f"2명 이상이 판정한 {ta['common_items']}개 중 모두 같음 {_pct(ta['all_agree'])} · 플라이스 카파 "
           + ("— (한 판정을 3명 이상이 해야 계산)" if ta['fleiss_kappa'] is None else
              f"{ta['fleiss_kappa']:.3f}({ta['fleiss_raters']}명 × {ta['fleiss_subjects']}개)") if ta else "") + " |",
        "",
    ]
    if ta:
        lines += ["## 담당자 쌍별 일치(도구 사용, 최종 판정)", "", "| 담당자 | 담당자 | 판정 수 | 일치 | 코헨 카파 |",
                  "| --- | --- | --- | --- | --- |"]
        lines += [f"| {p['a']} | {p['b']} | {p['n']} | {_pct(p['agreement'])} | "
                  f"{'—' if p['kappa'] is None else format(p['kappa'], '.3f')} |" for p in ta["pairs"]]
        lines.append("")
    if r["manual_agreement"]:
        mg = r["manual_agreement"]
        lines += ["## 수기 검토끼리 일치(참고)", "",
                  f"쌍별 평균 {_pct(mg['pairwise_mean'])} · 2명 이상이 판정한 {mg['common_items']}개 중 모두 같음 "
                  f"{_pct(mg['all_agree'])}", ""]
    if r["gold"]:
        g = r["gold"]
        lines += ["## 정답과 일치", "", "| 구분 | 일치 |", "| --- | --- |", f"| AI 판정(수정 전) | {_pct(g['ai'])} |"]
        lines += [f"| {n}(도구 사용, 최종) | {_pct(v)} |" for n, v in g["tool"].items()]
        lines += [f"| {n}(수기) | {_pct(v)} |" for n, v in g["manual"].items()]
        lines.append("")
    if t["per_reviewer_median_min"]:
        lines += ["## 담당자별 검토 시간 중앙값(도구, 분)", ""]
        lines += [f"- {n}: {v}분" for n, v in t["per_reviewer_median_min"].items()]
        lines.append("")
    lines += ["검토 시간은 건 화면이 보이고 창이 활성일 때만 셉니다. 정의: `docs/EVALUATION.md`."]
    return "\n".join(lines) + "\n"
