# Pilot of the model questions (one run, before the answer key was hashed)

Run on 2026-11-25, 18:01, once. The two built-in example cases 2026-0731 and 2026-0802 were judged with the
judgment model. Neither case is in the evaluation set. After this run the key, the criteria table and the
judge module were hashed (`GOLD_REVIEW.md`); no further pilot was made.

- Model: 소형 로컬 언어 모델 (GGUF, 2,497,280,256 bytes, SHA-256 `7485fe6f11af2943…`), llama-server build 11988.
- Server: our own process on 127.0.0.1:8183, CPU only, 4 threads
  (`-ngl 0 --device none -t 4 -c 4096 -np 1 --reasoning off --cache-ram 0`). Stopped after the run.
- Table: `docassist/criteria/example_event_v0.yaml` (example_event 0.5), threshold 0.80.
- Program: 0.5.0 at commit 7f16af9 plus the evaluation changes of this package (no engine file changed).

## What the model answered

Probabilities are the model's weight on each of the four choices (충족 / 불일치 / 보완 필요 / 판단 유보).

| Case | Item | Verdict shown | 충족 | 불일치 | 보완 필요 | 판단 유보 | Reason shown | First evidence |
|---|---|---|---|---|---|---|---|---|
| 2026-0731 | A-01 | 충족 | 0.9994 | 0.0000 | 0.0000 | 0.0006 | 확률 1.00 · 근거 행사계획서 1쪽 | 행사계획서 1쪽 |
| 2026-0731 | C-04 | 판단 유보 | 0.2070 | 0.0002 | 0.0008 | 0.7920 | 확률 0.79 · 문턱 0.80 미달 | 행사계획서 1쪽 |
| 2026-0731 | C-05 | 판단 유보 | 0.3571 | 0.0094 | 0.0014 | 0.6322 | 확률 0.63 · 문턱 0.80 미달 | 행사일정표 2쪽 |
| 2026-0802 | A-01 | 충족 | 0.9996 | 0.0000 | 0.0000 | 0.0004 | 확률 1.00 · 근거 행사계획서 1쪽 | 행사계획서 1쪽 |
| 2026-0802 | C-04 | 충족 | 0.9395 | 0.0000 | 0.0002 | 0.0603 | 확률 0.94 · 근거 행사계획서 1쪽 | 행사계획서 1쪽 |
| 2026-0802 | C-05 | 충족 (규칙) | - | - | - | - | 야간 프로그램 없음 · 해당 없음 | - |

The eleven rule and check items of both cases came out as the example defines them (2026-0731: B-02 불일치,
C-02 보완 필요, the rest 충족; 2026-0802: all 충족).

Time for one case with the model on the CPU: 28.8 s (2026-0731, three model items) and 15.9 s (2026-0802, two
model items). Other work was running on the PC.

## What was seen

1. **A-01** answers 충족 with almost all weight on both cases. The question reads the purpose, the programme
   table and the field «참가 대상».
2. **C-04 on 2026-0731 is held, not met.** The plan of this case lists three concrete lines (safety briefing,
   emergency contacts and first-aid staff, reporting of accidents), and the passage given to the model holds
   exactly these lines. The model put 0.79 on «판단 유보» and 0.21 on «충족». The shorter one-line plan of
   2026-0802 got 0.94 on «충족». The example expects 충족 for both. The prompt was inspected (no model call):
   it is complete and holds no scanned text, so the wording shows no defect; the answer is the model's.
3. **C-05 on 2026-0731 is held**, as the example expects: the safety table of the evening programme exists only
   as a scanned image. The model's own answer was «판단 유보» at 0.63, with 0.36 on «충족»; the item is held
   because 0.63 is below the threshold.

## Decision

No wording was changed: the three questions, the four choice texts and the system prompt stay as they were in
the pilot. A change could not have been tried again (one pilot only), and nothing in the prompt was wrong.

Consequence for the example: with this model on the CPU, case 2026-0731 shows C-04 as 판단 유보. After the
supplement bundle the case would then show 12 items 충족 and 2 held (C-04, C-05), where the example table expects
13 and 1. This is reported to the owner as it is.

Raw output of the run: `pilot_0.5.0.json` in this folder.
