# 서류 검토 보조 (DocAssist) 0.5.0

규정·기준 문서를 넣으면, 제출 서류를 그 기준에 항목별로 대조하고 근거 쪽을 보여 주며 검토 의견 초안을 쓰는 프로그램입니다. 판단은 담당자가 합니다.

Everything runs on this PC (127.0.0.1). Papers are read with kordoc, each check item of the standard is
judged by code rules or by a small local language model, and every finding points at the page it was read
from. Nothing leaves the machine.

## What a user does

1. «1 기준 문서 넣기»: put in the standards document in use (rules, a standards table, a guideline as HWPX,
   PDF or a spreadsheet). The program extracts the check items; the user reads them and applies them. With
   no standards document the built-in example standard is used, marked «예시 기준(가상)» on every screen
   and in every exported file.
2. «2 검토할 서류 넣기»: drop the submitted papers (zip, HWP, HWPX, PDF). They are grouped per case,
   classified by paper type, read, and judged item by item (충족 / 불일치 / 보완 필요 / 판단 유보).
3. Read the findings: «근거 보기» opens the page a finding rests on; a held item (판단 유보) asks for the
   decision of the 담당자.
4. Edit the opinion draft and press «확정»: the 검토의견서 is saved as HWPX and PDF.

«예시 서류로 써 보기» on the home screen loads a fictional case so the whole path can be tried at once.
Expert parts (data folder, judgment model, comparison study, record of outside connections, side-panel
pairing) stay behind «자세히».

## The built-in example

The example standard «공공시설 행사 사용 검토 기준(예시·가상)» (`docassist/criteria/example_event_v0.yaml`,
14 check items in four areas) and the example cases 2026-0731 and 2026-0802 are fictional. No institution
uses this standard, the numbers are placeholders, and every organisation, person and place is made up. The
example exists so that the program can be tried, tested and measured without real papers.

## Run (development)

```powershell
pip install -r requirements.txt
cd vendor/kordoc; npm install; cd ../..      # pinned document engine (MIT)
python -m samples.make_samples                 # fictional example bundles -> samples/out/
python -m docassist                            # opens http://127.0.0.1:8765 in the browser
```

Then press «예시 서류로 써 보기», or drop `samples/out/제출서류_2026-0731.zip` onto card 2 of the home
screen.

Judgment model (optional, git-ignored): a llama.cpp `llama-server.exe` under `vendor/llama/<build>/` and a
GGUF file under `models/`, or the two paths in `DOCASSIST_LLAMA_BIN` and `DOCASSIST_LLAMA_GGUF`. The program
starts the server itself on 127.0.0.1:8081 and stops only the process it started (`DOCASSIST_MODEL_AUTOSTART=0`
turns this off; `DOCASSIST_LLAMA_NGL=0` keeps it on the CPU). Without a model the three model items are
판단 유보 «판정 모델 미연결» and the rule and check items work as usual.

Side panel (Edge): `extension/README.md`. It fills the fictional application form `/mock/apply` on
127.0.0.1 from a case; log-in, consent and submit controls are never touched.

## Build

```powershell
python tools/build_dist.py --vendor-root vendor --gguf models/<model>.gguf
python tools/smoke_dist.py --exe dist\DocAssist_0.5.0\DocAssist.exe --cpu
```

The result is `dist/DocAssist_0.5.0/` (one `DocAssist.exe`, started by a double click, no installation)
and the split transfer set `dist/DocAssist_0.5.0_전송본/`. Details: `packaging/README.md`.

## Where things are

| Path | Content |
|---|---|
| `docassist/` | the program: server, reading, rules, checks, model judge, opinion, screens (`web/`) |
| `docassist/criteria/` | the built-in example standard |
| `samples/` | generators of the fictional example bundles and of the evaluation set |
| `extension/` | Edge side panel |
| `packaging/`, `tools/build_dist.py` | single-file distribution, licence notices, transfer set |
| `tools/` | build, smoke test, offline check, string scan, evaluation, screen capture, document export |
| `docs/ARCHITECTURE.md` | structure, data model, contracts between the parts, known limits |
| `docs/OFFLINE_TEST.md` | how «no outside connection» is enforced and how to check it again |
| `docs/EVALUATION.md`, `docs/eval/` | the fictional evaluation set and the measured results |
| `docs/MODEL_BENCH.md` | speed of the judgment model on the CPU |
| `docs/manual/운영매뉴얼.md` | user manual (HWPX and PDF made with `python tools/export_docs.py`) |
| `docs/screens/` | screen captures |

## Test

```powershell
python -m pytest
```

## Limits

- All example data is fictional. Results measured on it say nothing about real papers.
- A user's own standard is judged through the generic checks (required text, numbers against a limit,
  ratios, dates, required papers) and model questions. The variant guard and the consultation reader of
  the example use words that are fixed in the code (`docs/ARCHITECTURE.md`, «Known limits»).
- The program prepares the review. The decision and the confirmed opinion belong to the 담당자.
