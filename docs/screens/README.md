# Screens of DocAssist 0.5.0

Pictures of every screen of «서류 검토 보조», 1920x1080, in `v050/`. All of them show fictional data: the built-in
example standard («예시 기준(가상)»), the two bundled fictional cases and the fictional standards sample.

## How they were taken

- Tool: `tools/capture_screens.py --model` (it starts its own program on a loopback port with a fresh data
  folder, walks the screens with headless Chromium and stops what it started).
- The judgment model was connected and ran on the CPU only, so no picture shows a model item held for lack of
  a model. The model items of the two cases were judged before their pictures were taken.
- The data folder of the run was `C:\DocAssist\DocAssist_data`, the path the pictures show.
- The documents name the judgment model «소형 로컬 언어 모델». In picture 16 the model file name printed in the
  «판정 모델» block is shown as that phrase; nothing else on any picture was changed.
- The port number in the top bar is the free port of the run.
- With a model the tool also writes `06b_judge_model_row.png`. With the example cases the first row of the
  judgment table is already a model row, so that picture equals `06_judge_table.png` and is not kept.

## The pictures

| File | Screen | What it shows |
|---|---|---|
| `01_home_first_use.png` | Home, first use | Step «1 기준 문서 넣기» with the example standard in force and its mark; step «2 검토할 서류 넣기» with the drop zone, «파일 선택» (the one filled button) and «예시 서류로 써 보기»; the first-use card with the legend of the marks |
| `02_home_keyboard_focus.png` | Home | The same screen with the keyboard focus on the drop zone |
| `03_summary.png` | Case summary | Case 2026-0731: «확인할 항목 4건이 있습니다», the four count tiles, the items to check with «근거 보기» and «담당자 판단», «다음 할 일», the missing paper, the mark «예시 기준(가상)» |
| `04_summary_decision.png` | Case summary | A decision being recorded on a held item: the chosen verdict, the reason line, «판단 저장» |
| `05_evidence.png` | Evidence page | «근거 원문» of item B-02: the page of the plan with the found values marked; the papers on the left |
| `06_judge_table.png` | Detail, step 04 | The judgment table: a model row with its probability and the threshold label, rule rows («코드 판정») with their evidence links, «수정» |
| `07_evidence_search.png` | Detail, step 03 | The evidence search with its suggestions and the found lines |
| `08_opinion_gate.png` | Detail, step 05 | The opinion draft with the mark «예시 기준(가상)으로 만든 초안입니다» and «확정 전에 할 일» naming the decision still owed |
| `09_opinion_ready.png` | Detail, step 05 | The same draft once every decision is recorded: «확정 · 이력 기록» is open |
| `10_opinion_confirmed.png` | Detail, step 05 | The confirmed opinion: «확정됨», «HWPX 받기», «PDF 받기», the note that the files were saved |
| `11_processing.png` | Processing | A dropped bundle being sorted: the five steps |
| `12_processing_done.png` | Processing | All five steps done, with their counts; the model items follow |
| `13_summary_second_case.png` | Case summary | Case 2026-0802: «모든 항목 충족» |
| `14_processing_refused.png` | Processing | A bundle without a readable paper: what went wrong and what to do next, «검토할 서류 다시 넣기» |
| `15_home_cases.png` | Home | The two steps with the list of cases under them |
| `16_advanced.png` | Home, «자세히» | The expert parts: program, judgment model (connected), blocked outside connections, the comparison study, the extension pairing |
| `17_standards.png` | «검토 기준» | The drop zone for standards documents and the list with the example standard in use |
| `18_standards_found.png` | «검토 기준» | The check items drawn from the fictional standards sample, each «검수 전», with «기준 원문», «고치기», «확인» |
| `19_standards_edit_item.png` | «검토 기준» | One number item: its source clause and the edit form |
| `20_standards_applied.png` | «검토 기준» | The own standard applied: «이 기준으로 검토하고 있습니다», the part that could not be read, «예시 기준으로 되돌리기» |
| `21_home_own_standard.png` | Home | Step 1 with the own standard in force: no example mark, «검수 전 15개» |
| `22_case_rejudge_banner.png` | Case summary | A case judged with the earlier standard: the banner with «다시 판정»; no example mark |

## Taking them again

```
set DOCASSIST_LLAMA_BIN=<llama-server.exe>
set DOCASSIST_LLAMA_GGUF=<model .gguf>
set DOCASSIST_LLAMA_NGL=0
python tools/capture_screens.py --home <fresh folder with a neutral name> --model
```

The tool prints layout notes per screen (sideways scroll, clipped button text, more than one filled button, the
text «판정 모델 미연결») and writes its report into the data folder of the run, not next to the pictures.
