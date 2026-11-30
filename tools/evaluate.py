"""Evaluation command line (검증 도구). Development and evaluation sessions only; the app never runs it.

    # score the pipeline on an evaluation set (fictional stand-in: python -m samples.make_eval_set)
    python tools/evaluate.py run --set samples/out/eval --rules-only --label rules-0.5.0 --out docs/eval
    python tools/evaluate.py run --set samples/out/eval --model-url http://127.0.0.1:8183/v1 \
        --label model-cpu-t4-0.5.0 --hardware "CPU 4 threads, -ngl 0" \
        --model-file <model.gguf> --server-bin <llama-server.exe> --server-build b<number>
    python tools/evaluate.py run ... --before docs/eval/result_<earlier>.json      # adds an earlier-vs-now table
    python tools/evaluate.py run ... --compare baseline.csv                        # external baseline (no calls)

    # several runs side by side -> docs/eval/검증요약.md
    python tools/evaluate.py summary --results docs/eval/result_rules-0.5.0.json docs/eval/result_model-cpu-t4-0.5.0.json

    # compare a saved result with an external baseline (CSV case_no,item_id,verdict)
    python tools/evaluate.py compare --result docs/eval/result_model-cpu-t4-0.5.0.json --baseline baseline.csv

    # reviewer comparison (담당자 비교평가): exports from «비교평가 기록 내보내기» + the manual sheet
    python tools/evaluate.py reviewers --exports a.json b.json c.json --manual docs/eval/수기검토_기록지.csv \
        --gold samples/out/eval/gold.json --out docs/eval

Everything runs on this PC. A model URL must be loopback (127.0.0.1); no hosted or paid service is called.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from docassist import evaluate as ev  # noqa: E402


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _model_info(a: argparse.Namespace) -> dict | None:
    """What identifies the measured model: hashes and sizes, no file name (reports use a neutral name)."""
    if a.rules_only or not (a.model_file or a.server_bin or a.server_build):
        return None
    info: dict = {"name": a.model_name}
    if a.model_file:
        info["sha256"] = _sha256(a.model_file)
        info["bytes"] = Path(a.model_file).stat().st_size
    if a.server_bin:
        info["server_sha256"] = _sha256(a.server_bin)
    if a.server_build:
        info["server_build"] = a.server_build
    return info


def _run(a: argparse.Namespace) -> int:
    if not a.rules_only and not a.model_url:
        print("판정 방식을 고르세요: --rules-only 또는 --model-url http://127.0.0.1:<포트>/v1", file=sys.stderr)
        return 2
    before = json.loads(Path(a.before).read_text(encoding="utf-8")) if a.before else None
    result = ev.evaluate(a.set, model_url=None if a.rules_only else a.model_url, label=a.label, hardware=a.hardware,
                         baseline=a.compare, only=a.case or None, progress=lambda m: print(m, flush=True),
                         model_info=_model_info(a))
    jp, mp = ev.write_outputs(result, a.out, before=before, keep_run=a.keep_run)
    m = result["metrics"]
    v = m["verdicts"]["rule" if result["mode"] == "rules" else "all"]
    print(f"exact {v['exact']}/{v['n']} · recall(flagged) {ev._pct(v['flagged']['recall'])} · "  # noqa: SLF001
          f"precision(flagged) {ev._pct(v['flagged']['precision'])} · doc types {m['doc_types']['correct']}/"  # noqa: SLF001
          f"{m['doc_types']['n']} · evidence top-1 {m['evidence']['top1']}/{m['evidence']['n']} · "
          f"median {m['time']['median_s']} s · failures {len(m['failures'])}")
    print(f"wrote {jp}\nwrote {mp}")
    return 0


def _compare(a: argparse.Namespace) -> int:
    result = json.loads(Path(a.result).read_text(encoding="utf-8"))
    cmp = ev.compare_baseline(result["metrics"]["items"], ev.read_baseline(a.baseline))
    result["baseline"] = {"file": str(a.baseline), **cmp}
    out = Path(a.out or Path(a.result).parent)
    jp, mp = ev.write_outputs(result, out)
    print(f"agreement {ev._pct(cmp['agreement'])} · kappa {cmp['kappa']} · n {cmp['n']}")  # noqa: SLF001
    print(f"wrote {jp}\nwrote {mp}")
    return 0


def _summary(a: argparse.Namespace) -> int:
    results = [json.loads(Path(p).read_text(encoding="utf-8")) for p in a.results]
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    mp = out / "검증요약.md"
    mp.write_text(ev.summary_md(results), encoding="utf-8")
    print(f"wrote {mp}")
    return 0


def _reviewers(a: argparse.Namespace) -> int:
    exports = [ev.load_export(p) for p in a.exports]
    manual = ev.load_manual(a.manual) if a.manual else None
    gold = json.loads(Path(a.gold).read_text(encoding="utf-8")) if a.gold else None
    r = ev.analyse_reviewers(exports, manual, gold)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / f"reviewers_{ev._safe(a.label)}.json").write_text(  # noqa: SLF001
        json.dumps(r, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    mp = out / f"비교평가결과_{ev._safe(a.label)}.md"  # noqa: SLF001
    mp.write_text(ev.reviewers_md(r, fictional=bool((gold or {}).get("fictional", True))), encoding="utf-8")
    print(f"wrote {mp}")
    return 0


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(prog="tools/evaluate.py", description="DocAssist evaluation (local only)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="score the pipeline on an evaluation set")
    r.add_argument("--set", required=True, help="folder with the zip bundles and gold.json")
    g = r.add_mutually_exclusive_group()
    g.add_argument("--rules-only", action="store_true", help="no model: model items stay 판단 유보")
    g.add_argument("--model-url", default="", help="loopback llama-server URL, e.g. http://127.0.0.1:8183/v1")
    r.add_argument("--label", default="", help="name of this run (file names, report title)")
    r.add_argument("--out", default="docs/eval", help="output folder for result_<label>.json and the report")
    r.add_argument("--before", default="", help="an earlier result JSON to show first-vs-now")
    r.add_argument("--compare", default="", help="external baseline CSV (case_no,item_id,verdict)")
    r.add_argument("--hardware", default="", help="free text for the report, e.g. 'CPU 4 threads, -ngl 0'")
    r.add_argument("--model-file", default="", help="the model file the server loaded (its hash and size are recorded)")
    r.add_argument("--server-bin", default="", help="the llama-server binary (its hash is recorded)")
    r.add_argument("--server-build", default="", help="llama-server build as printed by --version, e.g. b11988")
    r.add_argument("--model-name", default="소형 로컬 언어 모델", help="how reports name the model")
    r.add_argument("--case", action="append", default=[], help="only this case number (repeatable)")
    r.add_argument("--keep-run", action="store_true", help="also store the raw per-case run in the JSON")
    r.set_defaults(fn=_run)
    c = sub.add_parser("compare", help="compare a saved result with an external baseline CSV")
    c.add_argument("--result", required=True)
    c.add_argument("--baseline", required=True)
    c.add_argument("--out", default="")
    c.set_defaults(fn=_compare)
    s = sub.add_parser("summary", help="several result JSON files side by side (검증요약.md)")
    s.add_argument("--results", nargs="+", required=True)
    s.add_argument("--out", default="docs/eval")
    s.set_defaults(fn=_summary)
    v = sub.add_parser("reviewers", help="reviewer comparison from app exports and the manual sheet")
    v.add_argument("--exports", nargs="+", required=True)
    v.add_argument("--manual", default="")
    v.add_argument("--gold", default="")
    v.add_argument("--label", default="session")
    v.add_argument("--out", default="docs/eval")
    v.set_defaults(fn=_reviewers)
    a = ap.parse_args(argv)
    try:
        return a.fn(a)
    except ev.EvalError as e:
        print(str(e), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
