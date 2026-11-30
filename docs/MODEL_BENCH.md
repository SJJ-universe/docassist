# Judgment model on the CPU: one bench

Measured 2026-11-25 with `tools/bench_llm.py` on DocAssist 0.5.0. One table, CPU only. The figures are from
the two built-in example cases (fictional). They say how long the model takes on this PC; how often it is right
is in `docs/EVALUATION.md`.

```powershell
python tools/bench_llm.py --bin <llama-server.exe> --gguf <model.gguf> --ngl 0 --label cpu-0.5.0
```

- Model: 소형 로컬 언어 모델, one GGUF file of 2,497,280,256 bytes (SHA-256 `7485fe6f11af2943…`).
- Server: llama-server build 11988, started by the program's own launcher (`docassist/model_server.py`) with
  `-ngl 0 --device none -c 4096 -np 1 --reasoning off --cache-ram 0`. The launcher sets no thread count, so the
  server used all 24 logical processors of the measuring PC (the accuracy run of `docs/EVALUATION.md` used 4
  threads and is slower for that reason). Graphics memory in use did not change during the run.
- The model answers with one letter per item. The three model items of a case share the first part of the prompt,
  which the server processes once per case.

## Result

| What | 2026-0731 (5 papers, one scanned table) | 2026-0802 (6 papers) |
|---|---|---|
| Model loaded and ready | 2.5 s (once) | |
| Time to the first screen: papers read, rule items decided, the case opens | 4.89 s | 2.40 s |
| Every item decided (model items judged behind the open case) | 14.28 s | 7.83 s |
| A-01, one call, median of 3 | 1.94 s (427 prompt tokens) | 1.86 s (360) |
| C-04, one call, median of 3 | 2.07 s (441) | 1.91 s (362) |
| C-05, one call, median of 3 | 4.05 s (732) | 2.59 s (495) |
| Prompt speed | 190 to 237 tokens/s | 204 to 214 tokens/s |
| Free writing, 128 tokens | 26.1 and 26.9 tokens/s | |

The first call of a case is slower (4.2 s and 4.3 s for A-01) because it processes the shared part of the prompt.

## What the model answered in the bench

| Case | Item | Shown | Weight on 충족 / 보완 필요 / 판단 유보 | Reason shown |
|---|---|---|---|---|
| 2026-0731 | A-01 | 충족 | 0.9986 / 0.0000 / 0.0014 | 확률 1.00 · 근거 행사계획서 1쪽 |
| 2026-0731 | C-04 | 판단 유보 | 0.0591 / 0.0006 / 0.9402 | 근거 부족(모델 판단) · 확률 0.94 · 담당자 확인 |
| 2026-0731 | C-05 | 판단 유보 | 0.5302 / 0.0010 / 0.4626 | 근거에 스캔본 글자 인식 포함(행사일정표 2쪽) · 담당자 원문 확인 |
| 2026-0802 | A-01 | 충족 | 0.9993 / 0.0000 / 0.0007 | 확률 1.00 · 근거 행사계획서 1쪽 |
| 2026-0802 | C-04 | 충족 | 0.8980 / 0.0002 / 0.1017 | 확률 0.90 · 근거 행사계획서 1쪽 |

(The bench also puts the C-05 question to case 2026-0802, which has no evening programme; the program itself never
asks it there and shows «야간 프로그램 없음 · 해당 없음».)

Two things to know:

1. **C-04 of case 2026-0731 is held**, although its plan lists a concrete safety plan and the example expects 충족.
   The same happened in the pilot (`docs/eval/PILOT.md`) and in 16 of the 18 cases of the evaluation set whose
   plan carries the concrete safety lines (15 of 18 in the first measurement; `docs/EVALUATION.md`, section 5).
2. **The weights depend on how the server is called.** Through the program's own server the shared part of the
   prompt is reused (this bench): C-04 of 2026-0731 gets 0.94 on 판단 유보. Through a server started by hand
   (the pilot and the accuracy run) the same item got 0.79. The verdict shown was the same here; near the threshold
   it need not be.

Raw output: `docs/eval/bench_cpu-0.5.0.json`.
