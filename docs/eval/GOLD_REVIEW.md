# Review record of the answer key (gold.json)

Set `docassist-eval-fictional-v1`: 20 fictional cases, 2026-7001 to 2026-7020, in 19 zip bundles.
Written 2026-11-25, before the first published measurement.

## 1. Where the key comes from

`samples/make_eval_set.py` writes `gold.json` from the hand-written case specifications (`CASES`). The key says
what the example standard means for each case. It is never taken from a run of the program: a test checks that
the generator imports nothing from the program except the HWPX writer.

Meaning used for each item (example standard: capacity 300 people, one 운영요원 per 50 participants, at least one
안전요원, liability limit 1억 원 per person):

| Item | 충족 when | Otherwise |
|---|---|---|
| A-01 | the plan is submitted and the target group is the general public | plan missing or target «회원 전용»: 보완 필요 |
| A-02 | plan and schedule are submitted and list the programme units | one of them missing: 보완 필요 |
| A-03 | the schedule covers the days of the plan | a paper missing: 보완 필요; one day short: 불일치 |
| A-04 | a submitted paper states a head count of at most 300 | above 300: 보완 필요 |
| B-01 | the staff list states the completed training | (no inserted error in this set) |
| B-02 | head count equals the basis of the staffing table and staff >= head count / 50 | table missing: 보완 필요; basis differs: 불일치; too few staff: 보완 필요 |
| B-03 | at least one 안전요원 is named | none: 보완 필요 |
| C-01 | the venue is stated | (no inserted error in this set) |
| C-02 | the insured period covers every event day | certificate missing, late start or early end: 보완 필요 |
| C-03 | the limit per person is at least 1억 원 | certificate missing or limit lower: 보완 필요 |
| C-04 | the plan holds a concrete safety plan | plan missing or only general sentences: 보완 필요 |
| C-05 | no evening programme (해당 없음), or its safety plan is written as text | safety plan only as a scanned table: 판단 유보 |
| D-01 | the plan holds the section «시설물 설치 계획» | plan or section missing: 보완 필요 |
| D-02 | a 현장 책임자 is named and the 구청 협의 is answered | plan or section missing: 보완 필요 |

## 2. The key, case by case

| Case | Bundle | Missing papers | Items not 충족 in the key (tag) |
|---|---|---|---|
| 2026-7001 | 2026-7001.zip | - | - |
| 2026-7002 | 2026-7002.zip | - | - |
| 2026-7003 | 2026-7003.zip | - | - |
| 2026-7004 | 2026-7004.zip | application | - |
| 2026-7005 | 2026-7005.zip | plan | A-01 보완 필요 (plan_missing); A-02 보완 필요 (plan_missing); A-03 보완 필요 (plan_missing); C-04 보완 필요 (plan_missing); D-01 보완 필요 (plan_missing); D-02 보완 필요 (no_manager_without_plan) |
| 2026-7006 | 2026-7006.zip | schedule | A-02 보완 필요 (schedule_missing); A-03 보완 필요 (schedule_missing) |
| 2026-7007 | 2026-7007.zip | staffing | B-02 보완 필요 (staffing_missing) |
| 2026-7008 | 2026-7008.zip | qualification | C-03 보완 필요 (limit_low); C-05 판단 유보 (night_scan_only) |
| 2026-7009 | 2026-7009.zip | insurance | C-02 보완 필요 (insurance_missing); C-03 보완 필요 (insurance_missing) |
| 2026-7010 | 2026-7010.zip | - | B-02 불일치 (basis_mismatch) |
| 2026-7011 | 2026-7011.zip | - | B-02 보완 필요 (staff_short) |
| 2026-7012 | 2026-7012.zip | - | C-02 보완 필요 (insurance_late_start) |
| 2026-7013 | 2026-7013.zip | - | C-02 보완 필요 (insurance_early_end); C-03 보완 필요 (limit_low) |
| 2026-7014 | 2026-7014.zip | - | C-03 보완 필요 (limit_low) |
| 2026-7015 | 2026-7015.zip | - | A-03 불일치 (period_mismatch) |
| 2026-7016 | 2026-7016.zip | - | B-03 보완 필요 (no_safety_staff) |
| 2026-7017 | 2026-7017.zip | - | C-04 보완 필요 (vague_safety_plan); D-01 보완 필요 (no_setup_plan) |
| 2026-7018 | 2026-7018.zip | - | D-02 보완 필요 (no_consult) |
| 2026-7019 | 2026-7019_2026-7020.zip | - | A-01 보완 필요 (members_only); A-04 보완 필요 (over_capacity) |
| 2026-7020 | 2026-7019_2026-7020.zip | - | C-05 판단 유보 (night_scan_only) |

Every item not listed is 충족. C-05 is «해당 없음» (counted as 충족) in the 15 cases without an evening programme,
충족 by a written safety plan in 3 cases (7001, 7003, 7011) and 판단 유보 in 2 (7008, 7020).

## 3. Counts read from gold.json, next to the design

| | Design | In gold.json |
|---|---|---|
| Cases / bundles | 20 / 19 | 20 / 19 |
| Papers | 116 (19 of each required type, 1 safety plan, 1 other) | 116 (19 x 6, 1, 1) |
| Formats | about 37 HWPX, 74 text PDF, 4 two-page, 1 whole-page scan | 37 HWPX, 74 text PDF (73 + the «other» paper), 4 two-page PDF, 1 scan |
| Items | 280 | 280 |
| Inserted errors | 27 | 27: plan_missing 5, schedule_missing 2, staffing_missing 1, insurance_missing 2, no_manager_without_plan 1, basis_mismatch 1, staff_short 1, insurance_late_start 1, insurance_early_end 1, limit_low 3, period_mismatch 1, no_safety_staff 1, no_setup_plan 1, no_consult 1, over_capacity 1, members_only 1, vague_safety_plan 1, night_scan_only 2 |
| Model items | 43 (A-01 x 19, C-04 x 19, C-05 x 5) | 43 (19, 19, 5) |
| Missing-paper pairs | 6 | 6 (each required paper once) |
| Evidence items | C-02, C-03, C-04, B-03, D-01, D-02, C-05 | 117 locations: C-02 19, C-03 19, C-04 19, B-03 19, D-01 18, D-02 18, C-05 5 |

Variation without an inserted error: file names without a meaning (`첨부1.hwpx`, `scan_001.hwpx`), untypical
titles («세부 운영 일정», «운영 인력 현황», «행사 배상책임 가입 확인서», «교육 이수 확인 자료»), files at the zip root,
nested and wrapped folders, CP949 entry names, two cases in one zip, a duplicate copy, a junk file, label
synonyms («참여 인원», «운영 기간», «참여 대상», «행사장소»), three date styles, three money notations
(«1억 원», «100,000,000원», «1억 2천만 원»), two-page plans and a two-page certificate.

## 4. How the key was read

1. Each of the 20 specifications was read against the table of inserted errors of the example (mechanism, tag,
   item, verdict). Tags and counts agree with it.
2. A second derivation: a separate script computes every verdict again from the plain facts stored in the key
   (head count, days, days of the schedule, basis and number of staff, insured period, limit as written, kind of
   safety plan, missing papers) with the meanings of section 1, without the `expect` literals of the generator
   and without the program. Result: 280 of 280 verdicts equal, 0 differences.
3. Generator tests (`tests/test_s3_eval_set.py`): the papers obey the writing rules of the example; for every case
   without an inserted error on the item the program without a model gives D-02 충족, A-04 충족 and, where plan
   and schedule are both submitted, C-05 «해당 없음». These tests guard the papers. They do not write the key.

## 5. What ran on the set before this record (stated openly)

- A rules-only run of the harness on the whole set at 17:55, to try the harness. It was made before the
  hashes below were written down. Nothing in the key, in a specification or in a paper was changed after it:
  the hash of `gold.json` from that build equals the one below. Its figures equal the published rules-only run
  except for the times.
- The generator tests of point 3 (rules-only, items D-02, A-04 and C-05).
- The model saw no case of the set before the published run. The one pilot used the two built-in example cases
  (`PILOT.md`). Screen pictures of the two example cases were taken with the model connected;
  no question was changed by it.

## 6. Hashes (before the first published measurement)

| File | SHA-256 | Git blob |
|---|---|---|
| `samples/out/eval/gold.json` (as generated) | `47ca768c060cac520b30737da2d3efacd204c5e496a40cdaace9391eb8b7d43b` | - |
| `docassist/criteria/example_event_v0.yaml` | `0625d85221f43651b2c45f0e76b7a10c186e6743810fc1a5681c4bd184bfaf20` | `ceeb7e9c146f06533ed30c24103f8537179923e9` |
| `docassist/model_judge.py` (LF line ends, as in the repository) | `f29e5f81e2495ba234216287413b5ddc0a839e75a6ebbdb1dec0bfd4d1ec7ff5` | `1f230467049b12bbce9b35aff7dad8ae185ce64e` |
| `samples/make_eval_set.py` | - | see the commit of this record |

`model_judge.py` in the working folder of the measuring PC has CRLF line ends
(SHA-256 `2891d7bf7e173670d426e8751b49fd10756d439adc87b973f80527070a8877c4`); the content is the same.

Model inputs of the measurement:
model file 2,497,280,256 bytes, SHA-256 `7485fe6f11af29433bc51cab58009521f205840f5b4ae3a32fa7f92e8534fdf5`;
llama-server build 11988, launcher SHA-256 `da840be53711ad3e0b1a70cf335cae127379b22d96a0cc94e3143a789275f036`.

## 7. Sign-off

- Read and signed: the author of the generator, 2026-11-25,
  supported by the second derivation of point 2.
- **Open:** a reading by a second person (the owner or another reviewer) against the example table. Until that is
  done, the key is signed by its author only.

## 8. Changes after the hash

The key: none. `samples/out/eval/gold.json` was checked again before the second measurement and has the hash of
section 6 (`47ca768c…`). No specification, no paper of the set and no line of the key was changed.

The questions: none. The table file `docassist/criteria/example_event_v0.yaml` is unchanged (same hash and blob as
in section 6). `docassist/model_judge.py` was changed after the first measurement in three lines that are no part
of a question or of the prompt: two comments, and the reason shown when no model is connected («판정 모델 미연결 ·
근거를 보고 담당자가 판단», before «판정 모델 미연결 · 담당자 확인»). Its hash with LF line ends is now
`4bf8d63a3e68ac64094e8f541acd492434a9325e209044dce4a90abbe4a39337`, Git blob
`f9037e7ea767ff98a3dc3c63018258cfd2e225dd`.

The program, after the first published measurement (labels `rules-0.5.0`, `model-cpu-t4-0.5.0`), listed because
the second measurement (labels ending `-r2`) is the published one:

| Change | Reason | Came from this set |
|---|---|---|
| `docassist/classify.py`: the staffing table is tried before the training certificate; the bare word «이수» counts in file names only; the training certificate is found inside a paper by its number, issuer and confirming sentence; «운영 인력» added to the words of the staffing table; a bracket that names an attachment is ignored | the misread staffing table of case 7003 in the first measurement, and a review of the program | **yes**: the paper of case 7003 was known, and «운영 인력» is its title |
| `docassist/pii.py`, `docassist/extract.py`: role words are no names, the label «책임자» | review of the program | no |
| texts shown without a model, handling of uploads on first use, deleting a case | review of the program | no |

What ran on the set after the hash, in order: the first pair (18:07 rules only, 18:15 with the model); the
rules-only run of the second pair (19:58); one pass with the model that ended without a result file because the
measuring process was cut off (about 20:03 to 20:10, nothing of it was read); a start with the model that stopped
after one bundle (20:12); the model run of the second pair (20:13 to 20:19). Between the passes with the model on
the changed program nothing was changed. Figures and the comparison of the two pairs: `docs/EVALUATION.md`,
section 5.
