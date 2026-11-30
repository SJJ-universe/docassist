# Evaluation (검증)

How DocAssist 0.5.0 is measured, how to run the measurement again, and what the figures mean. Reports for people
are Korean and live in `docs/eval/`.

**Every figure here comes from a FICTIONAL evaluation set of 20 cases (19 zip bundles) built for the built-in
example standard.** The figures show how the program handles the variation built into that set. They are not a
validation on real papers.

## 1. What is measured

| Target | Measured by |
|---|---|
| Recall (재현율) of problem items: 99% or more | `tools/evaluate.py run`, problem detection recall |
| Precision (정밀도): 90% or more | `tools/evaluate.py run`, problem detection precision |
| Evidence location: 99% or more | `tools/evaluate.py run`, first cited evidence |
| Median review time cut by 50% or more | reviewer comparison, `tools/evaluate.py reviewers` (not measured here) |
| Agreement between reviewers: 99% or more | reviewer comparison (not measured here) |
| Also reported | paper type classification, missing papers, case grouping, share of 판단 유보, time per case |

## 2. Evaluation set

An evaluation set is a folder with zip bundles and `gold.json`.

```powershell
python -m samples.make_eval_set          # -> samples/out/eval/*.zip + gold.json (about 40 s)
```

`samples/make_eval_set.py` builds the fictional set. Case numbers 2026-7001 to 2026-7020 are a fictional range.
Everything is invented: organisations named «가상…», placeholder names, 010-0000 phone numbers. Every case is an
application of a general group for an outdoor event of 2 or 3 days («일반단체 · 야외형»).

| Kind | Cases |
|---|---|
| complete and consistent | 7001 (with one paper of type «기타»), 7002 (PDF papers, two-page plan, training certificate as a whole-page scan, separate safety plan, ISO dates, files at the zip root), 7003 (file names without a meaning, untypical titles, nested folders, a junk file) |
| one required paper missing | 7004 application, 7005 plan, 7006 schedule, 7007 staffing table, 7008 training certificate, 7009 insurance certificate |
| staff | 7010: 160 people in the plan, staffing table made for 140 (B-02 불일치); 7011: 170 people with 3 staff at one per 50 (B-02 보완 필요) |
| insurance | 7012 starts after the first day, 7013 ends before the last day and limit 5천만 원, 7014 limit 9천만 원 (two-page certificate), 7008 limit 90,000,000원 |
| other findings by rule | 7015 schedule one day short (A-03), 7016 no 안전요원 (B-03), 7017 no section «시설물 설치 계획» (D-01), 7018 no «구청 협의» (D-02), 7019 320 people against a capacity of 300 (A-04) |
| evening programme (C-05) | safety plan as text: 충족 (7001, 7003, 7011); only as a scanned table: 판단 유보 (7008, 7020); none: 해당 없음 (the other 15) |
| judged by the model | only general sentences as safety plan: C-04 보완 필요 (7017); target group «회원 전용»: A-01 보완 필요 (7019) |
| formats and packing | HWPX, text PDF (one or two pages, «□» bullets), PDF with a scanned table image, label synonyms («참여 인원», «운영 기간», «참여 대상», «행사장소»), money as «1억 원», «100,000,000원», «1억 2천만 원», three date styles, two cases in one zip with CP949 entry names (7019 + 7020), a duplicate copy (7011) |

Counts (read from `gold.json`): 20 cases, 19 bundles, 116 papers (19 of each of the six required types, 1 safety
plan, 1 other; 37 HWPX, 74 text PDF, 4 two-page PDF, 1 whole-page scan), 280 items, 27 inserted errors, 43 items
that need the model (A-01 x 19, C-04 x 19, C-05 x 5), 6 missing-paper pairs, 117 evidence locations.

### Answer key

`gold.json` is the **case specification**, written by hand in `CASES` and never taken from the program (a test
checks that the generator imports nothing from the program except the HWPX writer). It states what the standard
means, not what the code does. How the key was read and its hash: `docs/eval/GOLD_REVIEW.md`. The one pilot of
the model questions, made on the two built-in example cases before the hash: `docs/eval/PILOT.md`.

```json
{"set": "docassist-eval-fictional-v1", "fictional": true, "criteria": {"id": "example_event", "version": "0.5"},
 "items": ["A-01", "..."], "model_items": ["A-01", "C-04", "C-05"],
 "bundles": [{"file": "2026-7019_2026-7020.zip", "cases": ["2026-7019", "2026-7020"]}],
 "cases": [{
   "case_no": "2026-7005", "bundle": "2026-7005.zip", "defects": ["missing_plan", "files_at_zip_root"],
   "documents": {"사용신청서.hwpx": "application", "...": "..."},
   "duplicates": [], "ignored": [], "missing_docs": ["plan"],
   "items": {"A-01": {"verdict": "supplement", "tag": "plan_missing", "model": false}, "...": {}},
   "evidence": {"C-02": [{"doc_type": "insurance", "page": 1}]},
   "facts": {"participants": 75, "period": ["2026-11-18", "2026-11-19"], "...": "..."}}]}
```

- `items[*].model` is true when the item needs the model's reading. Items settled by a precondition (C-05 해당
  없음) or by a missing paper are `false`, so a rules-only run is scored on them.
- `evidence` lists the accepted locations (paper type and page) for items that one paper decides
  (C-02, C-03, C-04, C-05, D-01, D-02, B-03).

A set of real papers uses the same layout with `fictional: false`.

## 3. Harness

Commands of the published runs (repository root, PowerShell). `tools/evaluate.py` starts no server: the person
who measures starts llama-server and stops it.

```powershell
python tools/evaluate.py run --set samples/out/eval --rules-only --label rules-0.5.0-r2 --out docs/eval

$p = Start-Process <llama-server.exe> -PassThru -WindowStyle Hidden -ArgumentList @(
  "-m", "<model.gguf>", "--host", "127.0.0.1", "--port", "8183", "-ngl", "0", "--device", "none", "-t", "4",
  "-c", "4096", "--alias", "docassist", "--no-webui", "-np", "1", "--reasoning", "off", "--cache-ram", "0")
python tools/evaluate.py run --set samples/out/eval --model-url http://127.0.0.1:8183/v1 `
    --label model-cpu-t4-0.5.0-r2 --hardware "CPU 4 threads, -ngl 0" --out docs/eval `
    --model-file <model.gguf> --server-bin <llama-server.exe> --server-build b11988
Stop-Process -Id $p.Id

python tools/evaluate.py summary --out docs/eval --results docs/eval/result_rules-0.5.0-r2.json `
    docs/eval/result_model-cpu-t4-0.5.0-r2.json docs/eval/result_rules-0.5.0.json `
    docs/eval/result_model-cpu-t4-0.5.0.json
python tools/bench_llm.py --bin <llama-server.exe> --gguf <model.gguf> --ngl 0 --label cpu-0.5.0
```

Each bundle is ingested with `pipeline.ingest` into its own temporary data folder (what the program does on an
upload); the stored results are read back and compared with the key. A rules-only run replaces the model client
with one that always answers «판정 모델 미연결». A model address must be 127.0.0.1; its `/health` is checked first.
`--model-file` and `--server-bin` record the hash and size of the measured files in the result; reports name the
model «소형 로컬 언어 모델».

Outputs: `docs/eval/result_<label>.json` (figures and one row per item) and the Korean report
`docs/eval/검증결과_<label>.md`; `검증요약.md` puts the runs side by side (the sentence under its first table, which
says which runs are the published ones, is written by hand and must be put back after a new `summary`).

### Definitions

- **Paper types**: for every paper of the key, the stored paper of the same file name. Accuracy = right / papers
  of the key. A stored file that is not in the key is listed as unexpected.
- **Missing papers**: precision and recall over (case, paper type) pairs.
- **Verdicts**: the machine verdict for every item of the key. 4 x 4 table and exact agreement, for all items,
  for the items without the model («rule»: rule items, the check item, and the items settled by a precondition
  or a missing paper) and for the model items. A rules-only run is headed by the 237 «rule» items, a model run by
  all 280.
- **Problem detection**
  - «판단 유보 counts as shown» (flagged): a problem in the key = not 충족; shown by the program = 불일치, 보완
    필요 or 판단 유보. A held item goes to the person, so it counts as shown.
  - strict: only 불일치 and 보완 필요 count, in the key and in the program's answer.
- **Share of 판단 유보**: held items / judged items.
- **Evidence location**: for items with a location in the key, first = the first cited evidence is on an accepted
  paper type and page; top 3 = one of the first three is.
- **Time per case**: from the creation of the case to the end of its processing (copy, read with character
  recognition, classify, mask, extract, index, judge). Unpacking the zip is not included. Other programs on the
  same PC make it longer.
- **Time to the first screen** (`tools/bench_llm.py`): the upload has returned and the case opens with the rule
  items decided; the model items are judged behind it.

### External reference point

`--compare baseline.csv` reads a CSV with the columns `case_no,item_id,verdict` (form:
`docs/eval/외부기준점_양식.csv`) and reports agreement, Cohen's kappa and each side's agreement with the key.
Nothing is sent anywhere.

## 4. Reviewer comparison (담당자 비교평가)

Behind «자세히» on the home screen. Manual sheet: `docs/eval/수기검토_기록지.csv` (its first line follows the
criteria table in use). Not carried out for 0.5.0; no figure exists.

- The reviewer's name (`GET/POST /api/eval/reviewer`) becomes the actor of overrides, opinion edits and
  supplement reviews while it is set.
- Active review time (`POST /api/cases/{id}/review/beat`): seconds while a case is visible and the window is in
  front; one beat credits at most 60 s.
- Export (`GET /api/eval/export`, «비교평가 기록 내보내기»): per case the times, per item the machine verdict and
  the final verdict. Practice cases are left out. No paper text.
- Analysis (`tools/evaluate.py reviewers --exports a.json b.json [--manual sheet.csv] [--gold gold.json]`):
  agreement between reviewers (pairs, Cohen's kappa, Fleiss' kappa from three reviewers), agreement with the key,
  median time with the tool against the manual sheet.

## 5. Results of 0.5.0 (2026-11-25)

**Published figures: the two runs with the label ending `-r2`.** They measure the program as it is committed.
Each mode was measured twice on this day: a first pair (`rules-0.5.0`, `model-cpu-t4-0.5.0`) and, after the
program was changed, the pair `-r2`. The first pair is kept as a record (its result files and reports stay in
`docs/eval/`, its figures are under «First measurement» below) and is no longer the published result. Program
0.5.0, table `example_event` 0.5 (the built-in example), key hash `47ca768c…` unchanged
(`docs/eval/GOLD_REVIEW.md`).

What a reader must know about the second pair:

- **The classifier was changed because of the first measurement.** Its one wrong paper type (case 7003) was
  finding 1 of the first pair, and the classifier was corrected for that kind of paper. «116 of 116 paper types»
  in the second pair is therefore a check that the correction works on the set that showed the fault, not an
  independent measurement of the classifier.
- The other changes between the pairs came from reviews of the program, not from this set: masking of personal
  data (role words), the label «책임자» in the reading of values, the texts shown without a model, the handling of
  uploads on first use. No model question, no threshold and no line of the key was changed
  (`docs/eval/GOLD_REVIEW.md`, section 8).
- **The model went over the set more than once.** After the first pair, one pass on the changed program ended
  without a result file (the measuring process was cut off after the last bundle; nothing of it was read), a
  second start stopped after one bundle, and the next pass is the published model run. Nothing was changed
  between these passes.
- `docassist/pii.py` was saved once more 24 seconds after the rules-only run of the second pair. The model run
  was made after that and scores the same 237 items without the model: all 237 verdicts and reasons are
  identical in both runs.

| | Rules only | With the model on the CPU |
|---|---|---|
| Label, result file | `rules-0.5.0-r2`, `docs/eval/result_rules-0.5.0-r2.json` | `model-cpu-t4-0.5.0-r2`, `docs/eval/result_model-cpu-t4-0.5.0-r2.json` |
| Items scored | 237 (items that need no model) | 280 (all) |
| Exact agreement | 235 / 237 (99.2%) | 260 / 280 (92.9%) |
| Wrong verdict (a definite verdict that differs from the key) | 0 | 0 |
| Held where the key says otherwise | 2 | 20 |
| Held, as the key says | 0 | 2 |
| Share of 판단 유보 | 0.8% (2 / 237) | 7.9% (22 / 280) |
| Inserted errors shown (held counts as shown) | 23 / 23 (100%) | 27 / 27 (100%) |
| Inserted errors found with a definite verdict (strict) | 23 / 23 (100%) | 23 / 25 (92.0%) |
| Precision, held counts as shown | 23 / 25 (92.0%) | 27 / 45 (60.0%) |
| Precision, strict | 23 / 23 (100%) | 23 / 23 (100%) |
| Evidence location, first / top 3 | 117 / 117 (100%) / 117 / 117 | 117 / 117 (100%) / 117 / 117 |
| Paper type classification | 116 / 116 (100%) | 116 / 116 (100%) |
| Missing papers | precision 6 / 6 (100%), recall 6 / 6 (100%) | the same |
| Case grouping | 20 of 20 | 20 of 20 |
| Time per case: median / mean / max | 2.80 s / 3.02 s / 5.11 s | 17.45 s / 19.52 s / 32.10 s |
| Wall time for the 20 cases | 65 s | 396 s |
| Model calls, median call | none | 44 calls, 9.17 s |
| Failures | 0 | 0 |

In the rules-only run the 43 model items all stay 판단 유보 «판정 모델 미연결»; over all 280 items that run agrees on
237 (the 235 above and the two cases whose key is 판단 유보).

Model: 소형 로컬 언어 모델, GGUF file of 2,497,280,256 bytes, SHA-256 `7485fe6f11af2943…`; llama-server build
11988, CPU only, 4 threads (`-ngl 0 --device none -t 4`). Other work ran on the same PC during the runs, so the
times are upper values for this PC, and the difference in time between the two pairs is not a property of the
program.

Time to the first screen (`tools/bench_llm.py --ngl 0 --label cpu-0.5.0`, `docs/eval/bench_cpu-0.5.0.json`, the two
built-in example cases; measured once, before the changes, and not repeated): 4.89 s and 2.40 s; every item
decided after 14.28 s and 7.83 s (`docs/MODEL_BENCH.md`).

### Confusion table of the model run (key x program)

| Key \ program | 충족 | 불일치 | 보완 필요 | 판단 유보 |
|---|---|---|---|---|
| 충족 | 235 | 0 | 0 | 18 |
| 불일치 | 0 | 2 | 0 | 0 |
| 보완 필요 | 0 | 0 | 21 | 2 |
| 판단 유보 | 0 | 0 | 0 | 2 |

### Every held item (no definite verdict was wrong)

Both runs, items without the model (the same two in both runs):

| Case | Item | Key | Program | Reason shown | Cause |
|---|---|---|---|---|---|
| 7005 | C-05 | 충족 (해당 없음) | 판단 유보 | 야간 프로그램 여부 원문 확인 · 행사계획서 없음 | The plan is missing. The program does not conclude «no evening programme» from the schedule alone and hands the item to the person. A deliberate hold; the key says 해당 없음 because the case has none. |
| 7006 | C-05 | 충족 (해당 없음) | 판단 유보 | 야간 프로그램 여부 원문 확인 · 행사일정표 없음 | The same with the schedule missing. |

Model run, model items (43): 25 as the key says, 18 held where the key says otherwise.

| Item | As the key says | Held |
|---|---|---|
| A-01 (19) | 18 충족, all with 1.00 | 1: case 7019 |
| C-04 (19) | 2 충족 (7002, 7016) | 17: sixteen cases with a concrete plan, and 7017 |
| C-05 (5) | 3 충족 (7001 0.91, 7003 1.00, 7011 0.99) and 2 판단 유보 (7008, 7020) | none against the key |

| Case | Item | Key | Program | Reason shown | Cause |
|---|---|---|---|---|---|
| 7001 | C-04 | 충족 | 판단 유보 | 근거 부족(모델 판단) · 확률 0.96 · 담당자 확인 | The model itself answered «판단 유보». Finding 2. |
| 7003 | C-04 | 충족 | 판단 유보 | 근거 부족(모델 판단) · 확률 0.93 · 담당자 확인 | as 7001. In the first measurement this item was 충족 with 1.00: finding 2. |
| 7006 | C-04 | 충족 | 판단 유보 | 근거 부족(모델 판단) · 확률 0.99 · 담당자 확인 | as 7001 |
| 7007 | C-04 | 충족 | 판단 유보 | 근거 부족(모델 판단) · 확률 0.95 · 담당자 확인 | as 7001 |
| 7011 | C-04 | 충족 | 판단 유보 | 근거 부족(모델 판단) · 확률 0.98 · 담당자 확인 | as 7001 |
| 7013 | C-04 | 충족 | 판단 유보 | 근거 부족(모델 판단) · 확률 0.93 · 담당자 확인 | as 7001 |
| 7015 | C-04 | 충족 | 판단 유보 | 근거 부족(모델 판단) · 확률 0.98 · 담당자 확인 | as 7001 |
| 7004 | C-04 | 충족 | 판단 유보 | 확률 0.54 · 문턱 0.80 미달 | The first choice of the model had less weight than the threshold 0.80 (the result file keeps this weight only, not the choice). Finding 2. |
| 7008 | C-04 | 충족 | 판단 유보 | 확률 0.77 · 문턱 0.80 미달 | as 7004 |
| 7009 | C-04 | 충족 | 판단 유보 | 확률 0.65 · 문턱 0.80 미달 | as 7004 |
| 7010 | C-04 | 충족 | 판단 유보 | 확률 0.69 · 문턱 0.80 미달 | as 7004 |
| 7012 | C-04 | 충족 | 판단 유보 | 확률 0.63 · 문턱 0.80 미달 | as 7004 |
| 7014 | C-04 | 충족 | 판단 유보 | 확률 0.66 · 문턱 0.80 미달 | as 7004 |
| 7018 | C-04 | 충족 | 판단 유보 | 확률 0.69 · 문턱 0.80 미달 | as 7004 |
| 7019 | C-04 | 충족 | 판단 유보 | 확률 0.65 · 문턱 0.80 미달 | as 7004 |
| 7020 | C-04 | 충족 | 판단 유보 | 확률 0.60 · 문턱 0.80 미달 | as 7004 |
| 7017 | C-04 | 보완 필요 | 판단 유보 | 근거 부족(모델 판단) · 확률 1.00 · 담당자 확인 | The plan holds two general sentences only. The model read that as «cannot judge», not as «plan insufficient». The inserted error is shown to the person but not named. |
| 7019 | A-01 | 보완 필요 | 판단 유보 | 확률 0.52 · 문턱 0.80 미달 | Target group «회원 전용». The model did not settle on one answer (0.52 for its first choice). The inserted error is shown but not named. |
| 7008 | C-05 | 판단 유보 | 판단 유보 | 확률 0.73 · 문턱 0.80 미달 | Held as the key says: the safety table of the evening programme is a scanned image. |
| 7020 | C-05 | 판단 유보 | 판단 유보 | 근거 부족(모델 판단) · 확률 0.87 · 담당자 확인 | Held as the key says. |

No inserted error was answered with 충족 in any of the four runs. No item was answered with a wrong definite
verdict in the published runs; the model gave no wrong definite verdict in any run.

### First measurement (kept as a record, not the published result)

Labels `rules-0.5.0` and `model-cpu-t4-0.5.0`, measured at 18:07 and 18:15 on the program as it was before the
changes. `docs/eval/검증요약.md` lists all four runs.

| | Rules only, first | With the model, first |
|---|---|---|
| Exact agreement | 234 / 237 (98.7%) | 260 / 280 (92.9%) |
| Wrong verdict | 1 (7003 B-02) | 1 (7003 B-02) |
| Held where the key says otherwise | 2 | 19 |
| Share of 판단 유보 | 0.8% (2 / 237) | 7.5% (21 / 280) |
| Inserted errors shown / found with a definite verdict | 23 / 23, 23 / 23 | 27 / 27, 23 / 25 |
| Precision, held counts as shown / strict | 23 / 26 (88.5%), 23 / 24 (95.8%) | 27 / 45 (60.0%), 23 / 24 (95.8%) |
| Evidence location, first | 117 / 117 | 117 / 117 |
| Paper type classification | 115 / 116 (99.1%) | 115 / 116 (99.1%) |
| Missing papers | precision 6 / 7 (85.7%), recall 6 / 6 | the same |
| Time per case: median / mean / max | 2.97 s / 3.29 s / 7.25 s | 21.43 s / 23.04 s / 48.30 s |
| Model calls, median call | none | 45 calls, 9.86 s |

What differs between the pairs, item by item. Every other verdict is identical. The reason texts are identical
too, except: the 43 items left without a model in the rules-only runs (new wording «판정 모델 미연결 · 근거를 보고
담당자가 판단»), B-01 and B-03 of case 7003 (they now cite the staffing table) and the weight of 7003 C-05 (0.98,
then 1.00).

| Case | Item | Key | First | Second | Why |
|---|---|---|---|---|---|
| 7003 | B-02 | 충족 | 보완 필요 «운영요원 배치표 없음 · 제출 필요» | 충족 | The staffing table of this case (file name `scan_001.hwpx`, title «운영 인력 현황») was taken for a training certificate (rules only, confidence 0.6) or, when the classifier asked the model, for a safety plan. It counted as missing: one wrong paper type, one wrong missing paper, one wrong B-02. After the correction of the classifier it is read as the staffing table. |
| 7003 | C-04 | 충족 | 충족 (1.00) | 판단 유보 (근거 부족, 0.93) | With the staffing table recognised, the parts of the prompt around the question changed, and the answer of the model changed with them. Finding 2. |

The model run of the second pair has one model call less (44 against 45): the classifier no longer asks the model
about the staffing table of case 7003. The exact agreement of the model run is 260 of 280 in both pairs because
the two changes of case 7003 cancel out.

### Findings for whoever maintains the program

1. **Corrected after the first measurement: a staffing table with an untypical name and title was taken for a
   training certificate.** The staffing tables of the example list the completed course of every person, so the
   words of the training certificate occurred once per row and outvoted the staffing words as soon as the file
   name and the title gave no hint (case 7003). `docassist/classify.py` now tries the staffing table before the
   training certificate, counts the bare word «이수» only in file names, and finds a training certificate inside a
   paper by what only it carries (a number, the issuer, the confirming sentence) and not by the name of a
   training; tests in `tests/test_s1_classify.py`. It also adds «운영 인력» to the words of the staffing table,
   and that is the title of the one paper of this kind in the set. The correction was written with that paper
   known, so the set cannot show how it does on other untypical staffing tables.
2. **C-04 with this model: a concrete safety plan is held in 16 of 18 cases** (15 of 18 in the first
   measurement). The passage given to the model is the section «안전관리 계획» with its three lines, complete and
   readable (checked without calling the model, at the first measurement). Cases 7001 and 7003 carry the same
   three lines. In the first measurement 7001 was held (0.96 on 판단 유보) and 7003 was 충족 (1.00); the prompts
   differed only in parts that do not belong to the question (the list of extracted values, the paper names, and
   the second and third passage). In the second measurement the paper types of 7003 are read correctly, those
   parts of its prompt changed, and 7003 is held too (0.93 on 판단 유보). So the answer of this model to this
   question is not stable against unrelated context. The built-in example case 2026-0731 shows the same hold
   (`docs/eval/PILOT.md`, `docs/MODEL_BENCH.md`). Not examined further: whether fewer or other passages, another
   wording of choice D («자료가 읽히지 않거나 판단하기에 근거가 부족하다») or another model file changes it. The pilot
   allowed one look only, and no question was tuned afterwards.
3. **The two inserted errors that need a reading (7017 C-04, 7019 A-01) come out as 판단 유보, not 보완 필요.**
   They reach the person, but the program does not say what is wrong.
4. **C-05 with a missing plan or schedule** is held by design (7005, 7006). The key counts it against the program
   because the case has no evening programme. If the hold is the intended behaviour, these two rows are the price.
5. **Weights differ between the two ways of calling the model** (the server of the program itself with the shared
   part of the prompt reused, and a server started by hand as in this measurement): `docs/MODEL_BENCH.md`,
   point 2. The published accuracy figures are from the second way. The built program uses the first.

## 6. Limits

- The set was written by the people who wrote the example standard; real papers vary in ways it does not cover.
- Twenty cases give coarse rates: one item is 0.4% of 280 and 3.7% of the 27 inserted errors.
- All 20 cases are of one type («일반단체 · 야외형»); other types are covered by tests, not by this set.
- The classifier was corrected with the one misread paper of this set known (section 5, finding 1); its figure
  on this set is not an independent one.
- The key was signed by its author; the reading by a second person is still open (`docs/eval/GOLD_REVIEW.md`).
- Times were taken on a developer PC with 24 logical processors while other work was running; the model run was
  limited to 4 threads. A PC with fewer or slower cores will be slower.
- Evidence locations cover the items that one paper decides; items that compare several papers are scored on
  the verdict only.
- No reviewer comparison was carried out.

## 7. Files

`samples/make_eval_set.py` · `docassist/evaluate.py` · `tools/evaluate.py` · `tools/bench_llm.py` ·
`docassist/review_log.py` · `docassist/routes_eval.py` · `docassist/web/js/eval.js` ·
`docs/eval/` (`result_*.json`, `검증결과_*.md`, `검증요약.md`, `GOLD_REVIEW.md`, `PILOT.md`, `pilot_0.5.0.json`,
`bench_cpu-0.5.0.json`, the two CSV forms) · tests `tests/test_s3_eval_*.py`.
