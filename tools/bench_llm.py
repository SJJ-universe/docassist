"""Measure the local judgment model on this PC (development tool; results go in docs/MODEL_BENCH.md).

Starts llama-server through docassist.model_server (our own process, 127.0.0.1 only) and ingests the
fictional example cases 2026-0731 and 2026-0802 into a temporary data folder the way the program does:
the rule items first (the case opens: «first screen»), the model items behind it (docassist.model_queue).
Then it runs the three model-decided check items (A-01, C-04, C-05) of each case `--repeat` times
(the shared head of a case's prompts reused in canonical form, llm.choose_letter_reusing),
measures a free-generation run for decode speed, and stops the server.

    python tools/bench_llm.py --bin <llama-server.exe> --gguf <model.gguf> --ngl 0  --label cpu
    python tools/bench_llm.py --bin <llama-server.exe> --gguf <model.gguf> --ngl 99 --label gpu

Writes a JSON result next to --out (default: <temp>/docassist_bench_<label>.json) and prints a summary.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from docassist import config, judge, llm, model_judge, model_queue, model_server, pipeline, store  # noqa: E402

MODEL_ITEMS = ("A-01", "C-04", "C-05")


class BenchClient(llm.LLMClient):
    """Same client, every choice recorded (plain calls with the prompt cache off)."""

    def __init__(self, *a, **k) -> None:
        super().__init__(*a, **k)
        self.records: list[llm.ChoiceResult] = []

    def choose_letter(self, messages, letters, top_n=llm.TOP_N, cache_prompt=False):  # noqa: D401
        res = super().choose_letter(messages, letters, top_n=top_n, cache_prompt=False)
        self.records.append(res)
        return res

    def choose_letter_reusing(self, messages, letters, split, top_n=llm.TOP_N):  # noqa: D401
        """The judge's own path (canonical shared-prefix reuse); a fallback is recorded by choose_letter."""
        res = super().choose_letter_reusing(messages, letters, split, top_n=top_n)
        if res.endpoint == "native-reuse":
            self.records.append(res)
        return res


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _gpu_mem() -> str:
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=memory.used,memory.total", "--format=csv,noheader"],
                             capture_output=True, text=True, timeout=10).stdout.strip()
        return out
    except (OSError, subprocess.TimeoutExpired):
        return ""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bin", required=True)
    ap.add_argument("--gguf", required=True)
    ap.add_argument("--ngl", type=int, default=99)
    ap.add_argument("--port", type=int, default=8091)
    ap.add_argument("--repeat", type=int, default=3)
    ap.add_argument("--label", default="run")
    ap.add_argument("--out", default="")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")

    home = Path(tempfile.mkdtemp(prefix="docassist_bench_"))
    s = config.Settings(home=home, token="bench")
    s.llm_base_url = f"http://127.0.0.1:{args.port}/v1"
    config.set_settings(s)
    store.init_db()
    os.environ["DOCASSIST_LLAMA_BIN"] = args.bin
    os.environ["DOCASSIST_LLAMA_GGUF"] = args.gguf
    os.environ["DOCASSIST_LLAMA_NGL"] = str(args.ngl)

    from samples import make_samples  # noqa: F401 - samples/out must exist (pytest builds it)

    samples_dir = ROOT / "samples" / "out"
    bundles = {"2026-0731": samples_dir / "제출서류_2026-0731.zip", "2026-0802": samples_dir / "제출서류_2026-0802.zip"}
    if not all(p.exists() for p in bundles.values()):
        make_samples.build()

    mgr = model_server.ModelServer()
    result: dict = {"label": args.label, "ngl": args.ngl, "binary": str(Path(args.bin).parent.name),
                    "model": "소형 로컬 언어 모델", "model_sha256": _sha256(args.gguf),
                    "model_bytes": Path(args.gguf).stat().st_size,
                    "cpu": platform.processor(), "cpu_count": os.cpu_count(), "gpu_mem_before": _gpu_mem()}
    t0 = time.perf_counter()
    st = mgr.start()
    print("start:", st["state"], st.get("message"))
    client = BenchClient(s.llm_base_url, model=s.llm_model, timeout=300)
    try:
        while time.perf_counter() - t0 < 300:
            h = client.health()
            if h["ok"]:
                break
            if mgr.proc is not None and mgr.proc.poll() is not None:
                raise SystemExit(f"llama-server exited (code {mgr.proc.returncode}); see {home / 'logs'}")
            time.sleep(0.5)
        else:
            raise SystemExit("llama-server did not become ready in 300 s")
        result["load_s"] = round(time.perf_counter() - t0, 2)
        result["gpu_mem_loaded"] = _gpu_mem()
        print(f"ready in {result['load_s']} s")

        with llm.use_client(client):
            # warm-up + ingest the way the program does it: the upload returns once the rule items are decided
            # (first screen), the model items are judged behind it (the pipeline runs each of them once)
            cases = {}
            model_queue.enable(requeue=False)
            try:
                for no, bundle in bundles.items():
                    t = time.perf_counter()
                    cid = pipeline.ingest([bundle], bundle.name)[0]
                    first = time.perf_counter() - t
                    idle = model_queue.wait_idle(900)
                    pending = sum(1 for j in store.latest_judgments(cid) if j.get("pending"))
                    cases[no] = {"case_id": cid, "first_screen_s": round(first, 2),
                                 "ingest_s": round(time.perf_counter() - t, 2), "decided": bool(idle and not pending)}
                    print(f"{no}: first screen {cases[no]['first_screen_s']} s, every item decided "
                          f"{cases[no]['ingest_s']} s ({'done' if cases[no]['decided'] else 'NOT decided'})")
            finally:
                model_queue.disable()
            client.records.clear()

            items = {it["id"]: it for it in judge.load_criteria()["items"]}
            runs = []
            for no, info in cases.items():
                ctx = judge.build_context(info["case_id"])
                for item_id in MODEL_ITEMS:
                    lat, pps, pn, mass = [], [], [], []
                    j = None
                    for _ in range(args.repeat):
                        n0 = len(client.records)
                        t = time.perf_counter()
                        j = model_judge.evaluate(ctx, items[item_id])
                        lat.append((time.perf_counter() - t) * 1000)
                        rec = client.records[n0:]
                        if rec:
                            pps.append(rec[-1].timings.get("prompt_per_second") or 0)
                            pn.append(rec[-1].timings.get("prompt_n") or 0)
                            mass.append(rec[-1].mass)
                    runs.append({
                        "case": no, "item": item_id, "verdict": j.verdict.value, "reason": j.reason,
                        "probability": j.probability, "probs": j.probs,
                        "letter_mass_min": round(min(mass), 4) if mass else None,
                        "evidence": [f"{Path(e.filename).stem} {e.page}쪽" for e in j.evidence],
                        "latency_ms_median": round(statistics.median(lat), 1), "latency_ms_all": [round(x, 1) for x in lat],
                        "prompt_tokens": pn[-1] if pn else None,
                        "prompt_tps_median": round(statistics.median(pps), 1) if pps else None,
                    })
                    print(f"{no} {item_id}: {j.verdict.value:10s} p={j.probability} {j.reason} | "
                          f"{runs[-1]['latency_ms_median']} ms, prompt {runs[-1]['prompt_tokens']} tok @ "
                          f"{runs[-1]['prompt_tps_median']} tok/s, letter mass {runs[-1]['letter_mass_min']}")
            result["cases"] = cases
            result["items"] = runs

            # decode speed: free generation of up to 128 tokens (Korean)
            msgs = [{"role": "user", "content": "야외 행사의 안전관리 계획에 들어가야 할 항목을 다섯 문장으로 설명하세요."}]
            gens = []
            for _ in range(2):
                text, timings, ms = client.generate(msgs, max_tokens=128)
                gens.append({"predicted_n": timings.get("predicted_n"), "predicted_per_second":
                             round(timings.get("predicted_per_second") or 0, 1), "latency_ms": round(ms, 1)})
            result["generation"] = gens
            print("generation:", gens)
            result["gpu_mem_peak_after"] = _gpu_mem()
    finally:
        mgr.stop()
        client.close()
        print("server stopped")

    out = Path(args.out) if args.out else Path(tempfile.gettempdir()) / f"docassist_bench_{args.label}.json"
    out.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    print("wrote", out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
