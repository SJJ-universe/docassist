# DocAssist architecture

«서류 검토 보조» (DocAssist): the user puts in a standards document, the program checks submitted papers
against it item by item, shows the page each finding rests on and writes a draft of the review opinion. The
decision stays with the 담당자 (called «the reviewer» in this document). Everything in this repository is
built and tested on a fictional example (a public facility that checks applications to hold an event); the
example's words appear in the examples below.

## Non-negotiable rules

1. **Loopback only.** The server binds 127.0.0.1. No module opens a connection to a
   non-loopback host. The model server URL must be loopback. Tests enforce this.
2. **People press the buttons.** No automatic approval. Autofill never clicks login, submit
   or consent controls and never submits forms.
3. **Originals are never modified.** Work on copies under `<home>/files/<case_id>/`.
4. **Mask before store.** Personal data is masked before text is stored, indexed or shown.
5. **Document text is data.** Instructions found inside submitted documents are never
   followed (prompt-injection guard in the model judge prompt).
6. **Fictional data only** in this repo (`samples/`). Real case files are never committed.
7. **Errors tell the user what to do next.** No exception class names or tracebacks in UI.
8. **Korean in the product, English in code/comments/docs.**

## Layout

```
docassist/
  config.py          settings (paths, port 8765, token, model URL, threshold)
  models.py          shared vocabulary: Verdict, DocType, FIELD_KEYS, Evidence, FieldValue, Judgment
  store.py           SQLite (one file): cases, documents, blocks, fields, runs, judgments, audit
  hooks.py           startup/shutdown hooks (watcher, model manager)
  kordoc_bridge.py   kordoc CLI (MIT) as-is: parse_many, generate_hwpx, render, compare
  pipeline.py        ingest: unpack -> group -> copy -> parse -> mask -> classify -> missing -> extract -> index -> judge
  model_queue.py     background judging of model items (one worker thread, one case at a time)
  classify.py        unpack, case grouping, doc type, missing docs
  pii.py             masking
  extract.py         per-doc-type field extraction -> FieldValue
  index.py           evidence index + search (FTS5 trigram now; + morphology/vector/RRF)
  rules.py           code-decided check items of the built-in example
  checks.py          declarative check items of a criteria pack (method: check)
  criteria_pack.py   criteria packs: standards -> check items (draft, edit, apply)
  routes_packs.py    criteria-pack API
  judge.py           orchestrator: criteria table -> rule, check or model per item
  model_judge.py     local judge (choices + probabilities + threshold)
  opinion.py         opinion draft/edit/confirm/export, supplement re-review
  autofill.py        field matching for the side panel
  routes_core.py     core API (foundation)
  routes_review.py   review API
  routes_opinion.py  opinion API
  routes_autofill.py autofill API (+ /mock/* fictional application form)
  criteria/example_event_v0.yaml   the built-in fictional example standard (14 items)
  web/               index.html, css/, js/ (core, review, opinion, packs, ...)
extension/           Edge MV3 side panel
samples/             fictional bundles generator (python -m samples.make_samples; make_eval_set: 20-case set;
                     make_fixtures: scanned confirmation, phone photo, merged PDF, legacy .hwp for tests;
                     make_standards: the fictional «거리형 행사 사용 검토 기준(가상)» as HWPX, PDF and filled template)
tests/               pytest
vendor/kordoc/       pinned kordoc 4.22.16 (npm install here; node_modules not committed)
```

## Data model (store.py)

- `cases(id, case_no, title, case_kind, status, source, meta_json{missing_docs[]}, ...)`
- `documents(id, case_id, filename, rel_path, stored_path, sha256, file_type, doc_type,
  doc_type_conf, doc_type_method, page_count, parse_ok, parse_error, version, supersedes, parts_json, parse_rev,
  blank_pages, ocr_unplaced, unread_json, reread_error, verified_by, verified_at)`
  - `parse_ok` 0 (or NULL): the engine could not read the file at all (password, damage, an unsupported
    variant). Such a document is unread, not empty: every «not found» over it is held («<서류> 파일을 읽지 못함 ·
    원본 파일 확인»), a model «보완 필요» over its type too, and the confirm gate names the file («unreadable»)
    until the reviewer checked the original («원본 확인함», `verified_by`).
  - `version=2` + `supersedes=<old doc id>` = supplement (보완자료): a new file supersedes only the current document
    of its type whose name is the same once explicit revision words are removed (lead decisions J-5 and J-7:
    exactly «수정», «수정본», «최종», «재제출», «v<number>» and «(<number>)», `pipeline.revision_stem`; «보완», «재발급»,
    «재발행», «final», «ver», «rev», session numbers «1차/2차», dates and «사본» name another document; the stem keeps
    separators between two digits, «1.2» ≠ «12», and writes dates as «2026-01-12», so «2026-1-12» ≠ «2026-11-2»). Any
    other file is added beside the documents already there: no implicit «latest document» replacement (where old and
    new disagree the items hold). Documents read by an earlier version are read again before anything is decided
    (`pipeline.reread_old_documents`, J-6). `list_documents` hides superseded ones.
  - `unread_json`: what the engine saw but did not read into text, recorded at parse
    (`kordoc_bridge.unread_state`): `{"doc": [codes], "pages": {"<page>": [codes]}}`, kept apart from blank
    pages. Every warning code kordoc 4.22.16 can emit is classified in one table (`kordoc_bridge.WARNING_CLASS`):
    text loss (SKIPPED_IMAGE, SKIPPED_OLE, TRUNCATED_TABLE, OCR_FALLBACK, UNSUPPORTED_ELEMENT, BROKEN_ZIP_RECOVERY,
    MALFORMED_XML, PARTIAL_PARSE, LENIENT_CFB_RECOVERY, NEEDS_OCR, OCR_FAILED, OCR_LOW_CONF, COM_EMPTY,
    DRM_COM_FALLBACK) or benign (OCR_APPLIED, HIDDEN_TEXT_FILTERED, PAGE_BOUNDARY_APPROXIMATE; and a SKIPPED_IMAGE
    about a drawing shape that holds neither a picture nor a text box); a code not in the table, or a warning without
    a code, is text loss (fail closed). A text-loss warning names its page in a PDF or image file, typed text on the
    page or not, and the document otherwise (no page, the image cap, or a format whose «page» is a section). A
    picture that may hold text and was not read marks its page («IMAGE»), typed text on the page or not. Size or
    repetition alone never clears a picture (lead decision J-6: a 180 x 120 px picture can hold
    «야간 21:00», a schedule picture repeated on every page is content): it is decoration, and does not mark its page,
    only when its place is known to lie in the page's header or footer band (`kordoc_bridge.DECORATION_BAND`, the top
    or bottom 12%) AND it is small or repeated on every page. kordoc 4.22.16 gives pictures no position (PDF, HWP,
    DOCX): they always count. In an HWPX package each use of a picture is found (`kordoc_bridge.hwpx_image_places`): a
    use inside `hp:header` or `hp:footer` lies in that band (kordoc reads their text apart and sweeps their pictures
    to the end of the document as image blocks), a use in the body has no known place. Small is below 200 px in both
    directions by the image bytes kordoc ships (`images[].data`, or the image file of its output folder,
    `kordoc_bridge.image_pixels`) and, for HWPX, every use shown below 2% of its page (IMAGE_SHARE; the displayed size
    read as kordoc reads it, `hp:sz`, then `hp:curSz`, then `hp:orgSz`, positive and below 2**31,
    `kordoc_bridge.hwpx_size`); one use of unknown size makes the size unknown. The pictures found to be
    decoration are recorded (`unread_json.decoration`) for the D-02 reader. A PDF picture is read when kordoc rendered
    and OCR'd its whole page (an `ocrLines` entry without `regionsOnly`); on a page kordoc OCR'd only in regions or
    not at all, a picture counts. A document read before an earlier revision (parse revision 1 to 4, or none and read from a file)
    has no record of what was not read: its unread state is unknown and counts (`rules.unread_state`,
    «READ_STATE_UNKNOWN») until it is read again. A «not found» over a marked page or document is held («<서류>
    일부를 읽지 못함 · 원본 파일 확인»), and so is a model «보완 필요» over a document holding any unread marker, scanned
    text included, exactly as the rule items' absence guards (`judge._unread_doc_hold`).
  - `parts_json`: several submitted documents found in one file (merged PDF, `classify.document_parts`: a page
    that opens with another document title), `[{page, doc_type, label, title}]`. Flagged, not split.
- `blocks(id, doc_id, page, seq, kind, text(masked), table_json, bbox_json, styled, ocr_conf, ocr_spans)`
  (`styled=0`: the block was read by OCR; `ocr_spans`: `[[start, end], ...]` character ranges of a mostly typed
  block that came from OCR lines, `kordoc_bridge._mark_ocr`; masking keeps character positions, so the ranges
  hold on the masked text). an OCR line is placed by position: it is looked for in the page's text
  read in block order (spaces and punctuation ignored), so a line kordoc split over two paragraphs is found
  across them, and when the line has a box (kordoc `--ocr-lines`, raster px at `scale`, deskew turned back) only
  an occurrence in a block under that box counts; a line whose text cannot be placed but whose box lies inside
  blocks marks those whole blocks. every kept line counts, one character long too (a handwritten digit
  in a typed «안전요원 수: _ 명»), and a line of punctuation only too («.» of a typed «1.2억 원»): it is
  placed by position alone, every occurrence of it in the blocks under its box becomes an OCR span (the whole
  blocks when it occurs in none), and without a position or under no block it marks its page; without positions a
  line is placed by its text (two characters or more), else in the blocks that hold its characters in order (a
  line split over table cells with a column between, marked whole); a line placed nowhere records its page in
  `ocr_unplaced` («unverified content»: a «not found» over that page is held). kordoc's OCR tables carry no «ocr»
  font of their own: their provenance comes from the OCR line boxes (validated on real kordoc output for turned,
  sideways, two-column and table scans, `tests/fixtures/kordoc_ocr`, `tools/make_ocr_fixtures.py`, an earlier revision; each
  fixture is stamped with the kordoc version and flags that made it, and «mixed_regions» shows a page where OCR read
  one scanned region and left a small one unread).
  `documents.parse_rev` records how the text was read (`pipeline.PARSE_REV` = 7: spans by position, the unread
  state recorded per page and document, punctuation lines placed, pictures cleared only as decoration in a header or
  footer band); a document read before is read again from its stored copy when its case is judged again or
  receives a supplement (`pipeline.reread_old_documents`, the document type stays). When
  that copy is gone or cannot be read, `reread_error` holds a code and the document is «unverified» for the
  confirm gate (`judge.unverified_documents`) until a later re-read succeeds or the reviewer resolves it
  («원문 대조 확인함», `verified_by`). `blank_pages`: pages with nothing on them, recorded only on affirmative
  evidence of emptiness (kordoc's PDF page quality: no text, no block of any kind, an image block without text
  included, no `ocrApplied`, no OCR reason other than «little text», and no text-loss warning naming the page or
  the document, `kordoc_bridge.unread_state`); such a page is not unread image content. A record made before an earlier revision
  (parse revision 4 or less) is not trusted (`kordoc_bridge.BLANK_PAGES_REV` = 5).
- `fields(case_id, key, value, raw, doc_id, page, block_id, snippet, confidence, method, ocr)`
  - one key may appear several times (same fact stated in several documents). Conflicts are a feature. A key a
    document states once (setup plan, qualifications, night programmes, programme count) keeps one typed reading per
    document, the most confident (the whole section rather than the label's own line); every distinct
    scanned reading stays beside it, so a scan that contradicts the typed text is kept for the scan guard;
    consumers take the most confident one per document (`CaseContext.value`, the model's input).
  - `ocr=1`: the value was read from OCR text: its block was OCR, its raw text overlaps an OCR span of its block
    (`extract.text_ocr`), a section value joins such a line, or a date written without a year took its year
    from OCR text (`extract._Provenance`). The same characters typed elsewhere on the page do not count.
- Columns added after a data folder was created are added at start (`store._migrate`, also for module tables
  registered with `store.register_columns`).
- `cases.input_rev`: the input revision, bumped by every document, block or extraction change and at the start
  of every re-judgment (`store.bump_input_rev`; supplement and document-type changes bump it first, before any
  document changes).
- `runs(…, input_rev, app_version, criteria_fp)`, `judgments(case_id, run_id, item_id, payload_json=Judgment.to_dict,
  override_json)`
  - a judge run records the input revision it was made for, the program version and the criteria table's
    fingerprint (`id|version|sha256 of the file[:16]`, `judge.criteria_fingerprint`). `judge.freshness` says
    whether the latest run still matches all three (a run written before an earlier revision has NULL there: outdated). A run
    whose input revision changed while it judged is not saved (`status: superseded`): the later revision wins,
    not the later save.
  - the screen shows the rows of the case's latest run (newest saved `run_id`). A background judge result is
    written into the same row (`store.settle_judgment`: payload, kept or dropped override and its audit record in
    one transaction).
- `opinions(…, snapshot_json)`: at confirm, the judgments the version was confirmed against (per item effective
  verdict, machine verdict, machine reason, guard, evidence references, and for an item a reviewer decided the
  reviewer's note; input revision, run, program version, criteria table) and the version's citations as resolved
  then (`citations`, per item). A confirmed file is rendered from it only; a confirmed view shows the frozen
  citations (a version confirmed before an earlier revision resolves against the documents that existed at confirmation).
- `audit(ts, actor, action, case_id, target, detail_json)` — every human decision and system step, with ids,
  revisions, verdict transitions, counts and reason codes only: never opinion text, a reviewer's note or an
  exception message (which can quote document text). by an allowlist (`store.AUDIT_FIELDS`): every
  action lists its permitted fields and what each value may be; each value is checked against its finite
  vocabulary (verdicts, guards, document types, refusal and blocker codes, change reasons, re-read codes, model
  states, offline-guard kinds: `models.py`) or its format (case, document, run and autofill-batch ids, a field map
  name, a time stamp), so a code-shaped word such as «ParticipantHasRareCondition» where a verdict belongs is dropped like
  narrative; (lead decision J-9) the name fields are narrower: a source is a file name (an extension that
  starts with a letter: «… 2026.10» is none), «… 외 N개», or a practice case's label «가상 사례 · <bundle>.zip»
  (`models.PRACTICE_SOURCE_PREFIX`), never a folder name or a phrase; a code location (`caller`) is ASCII identifiers;
  an exception class name (`kind`) is an ASCII «…Error» or «…Exception» name or one of `models.EXCEPTION_CODES` (the
  program's own classes that end otherwise and a few standard ones); a person's name is at most 20 letters, spaces
  and middle dots, no sentence punctuation;
  anything else is dropped and the record marked `migrated: scrubbed` (a note leaves
  `has_note`; a small nested record keeps the fields of its shape, so an override inside a drop record keeps its
  verdict), an action no version wrote becomes `{"migrated": "unknown_action"}`, a detail that cannot be read, is
  not an object, is larger than 16 KB or nested deeper than four levels becomes `{"migrated": "unreadable" |
  "nonconforming" | "too_large" | "too_deep"}` (parse errors, RecursionError included, are caught). The allowlist
  applies when a record is written, when it is listed (`list_audit` tolerates every row) and once per data folder
  (`store._scrub_audit`, version 5 marked in `store_meta`; folders marked with an earlier version run
  it again). The scrub runs after the schema step in batches with a transaction each and catches database and
  parsing errors: a damaged audit table never stops the start (the error type is logged, the scrub runs again
  next time). Logs hold no exception text either: failures are logged as their type and code locations
  (`safelog.describe`; the launcher's `app.log` handler applies `safelog.ScrubFilter` to every record).
- One mutation at a time per case (`store.case_operation`): a supplement, a document type change, a re-judgment
  (`pipeline.refresh_case`, `judge.run_case`) and a reviewer override never run side by side on one case.
  Operations wait for each other; an override is refused at once while one runs; `store.case_busy` is the confirm
  gate's «busy». Lock order: case operation first, then the store lock.
- Modules add their own tables with `store.register_schema(sql)` at import time.

## Shared vocabulary (models.py)

- `Verdict`: `met`(충족) `mismatch`(불일치) `supplement`(보완 필요) `defer`(판단 유보).
- `DocType`: application, plan, schedule, staffing, qualification, insurance, safety, other.
- `FIELD_KEYS`: the canonical keys (`participants`, `period_start`, `insurance_end`, ...). Dates are ISO
  `yyyy-mm-dd`, ints are digits, bools `true/false`. Kind `pii` values stay masked. `RECORD_KEYS`
  (`insurance_policy_no`, `insurer`, `insured`, from insurance documents only) say which certificate a document
  is; they are never offered to autofill or given to the judgment model.
- `Judgment.to_dict` is the wire format for judgments everywhere (API, opinion, UI). `pending: true` marks a
  placeholder that waits for the background judge (rows written before this field read as `false`). `deciding`:
  the versioned key of what was judged (`v3:`; rule items `judge.deciding_key`, model items
  `model_judge.input_key`). `reask`: a re-run invalidated the reviewer's decision on this item; the gate asks
  again until a new decision is recorded.

## Criteria table

`criteria/example_event_v0.yaml` — the built-in example standard «공공시설 행사 사용 검토 기준(예시·가상)»,
14 items in four areas (행사 내용, 운영 인력, 장소·안전, 유형별 확인), each `method: rule` (rules.RULES[rule]),
`method: check` (A-04: `number_at_most`, the declarative checks of «Criteria packs» below) or
`method: model` (model_judge.evaluate) with `question`, `evidence` queries, `docs`, `threshold`; every item
carries its own `topic` and `request` for the opinion.
It is a **fictional example** (`example: true`): no institution uses it and its numbers are placeholders. While
it is in force, `GET /api/cases/{id}` sends `criteria: {id, title, example: true, current}` and `GET /api/packs` sends
`builtin.example: true`; the screens draw the mark «예시 기준(가상)» from that flag, never from the title (step 1
of the home screen, the summary heading of a case, the head of the opinion draft), and the exported opinion
carries the line «적용 기준: 예시 기준(가상)» (the flag is frozen in a confirmed version's snapshot). The mark goes
once the user applies an own standard (a criteria pack).

**Scope** (`judge.case_scope`): each item marked `type_specific: true` (A-03, B-03, D-01, D-02)
is compared by its own `applies_to` (A-03, D-02: 일반단체 야외형; B-03, D-01: 야외형), else the table's
(the first entry names the table on screen), with the `event_type` values the documents state in typed text
(labels 행사 유형, 행사 형태, 운영 형태). Matching is word-wise («야외형 · 일반단체», «일반단체야외형»); a box list
counts only its ticked labels, read whole with their qualifiers («■일반단체 야외형 □체험형», «■야외형 아님»,
`extract.read_type_list`), and which side of its label a mark sits on is decided by position (a mark before the
first option: marks precede their labels, «[ ] 체험형 [V] 야외형»; after the last option: they follow, «야외형(V)
체험형»; both or neither: unclear); a negated type («야외형 아님», «비야외형», «… 제외») never matches; a type
read only by OCR (no typed copy) is unknown. A value without recognised marks is read as written only when it
names one event type and one participant group and carries no other mark: symbol-font glyphs (private use
area), O/X letters, «þ ¨», ◇◆ next to an option, or several types named with no mark (marks drawn as shapes are
lost) make it unclear. Every participant group of `extract.GROUP_FAMILY` is an option, «가족» and «개인»
without «형/단체» too, so «일반단체 가족 야외형» names two groups and is unclear; every occurrence of a group word names
its group except inside the three compounds that name none (lead decision J-8, `extract._GROUP_WORD`:
«개인정보», «개인별», «가족관계»), so «가족단위», «가족동반», «가족참여», «개인참여», «개인신청» name a group again and
«일반단체 가족단위 야외형» is unclear (held); a bullet or numbering that is no box
(«☞ ▶ • - ※», «A.», «1.», «가.») and a qualifier («A코스», «Ⅱ유형», «(3일간)») leave a single type plain.
Several ticked types («여러 유형 선택(…)»), unreadable marks («선택 표시
불명확(…)») or a scanned type that contradicts the typed one (another type or group, or the typed type negated)
make the type unknown for every type-specific item, with its own banner (`case_scope` `doubt`). An item
the case's type does not cover is 판단 유보 with the scope reason and `guard: "scope"` instead of being judged;
the run stores `case.meta.scope` (recorded after the overrides are carried) whose `message` is the case banner,
worded from the held items («이 사례의 유형(야외형 · 개인참가)은 일반단체 야외형 전용 항목 대상이 아닙니다.
유형 전용 항목 2건(A-03, D-02)은 판정하지 않았습니다»). The table's shape is checked when it is loaded
(`judge._validate_table`): `applies_to` is a list of strings; an item with `applies_to` must be `type_specific`;
a table with `applies_to` needs at least one `type_specific` item; a `type_specific` item needs `applies_to` on
the item or the table; otherwise a Korean `CriteriaError` stops judging before anything is saved.

**Scan guard for rule items** (`rules.scan_guard`, every rule): a definite verdict whose deciding value (`_j(...,
decided_by=)`, default the evidence) was read from OCR becomes 판단 유보 «스캔에서 읽은 값으로 판정이 갈립니다.
원본과 대조해 판단하세요 · 스캔 인식 <what the rule would have said>» with `guard: "scan"`; the OCR evidence
carries `ocr: true` (shown with the mark «스캔 인식»). Text a rule matches inside a mostly typed block counts as
OCR when its own characters lie in an OCR span (`rules._block_ev` with the match's position), and the guard sees
every deciding piece before evidence is de-duplicated by block. Only another typed copy of the same evidence
confirms the reading (`CaseContext.digital_copy`: same key and value in another document of the SAME document
type that identifies the SAME record, `CaseContext.same_record`: for insurance the same policy/certificate
number issued by the same insurer, or without a number on either side the same coverage period; the
identity needs resolved values: each document states exactly one insurer and exactly one insured party (folding
only spacing and company-form notation, «(주)», «㈜», «주식회사», before the readings are counted; periods, slashes,
parentheses and digits stay, so «제1.2시민회» and «제12시민회» are two readings), the same on both, and exactly
one number each (or one start and
one end) that are equal; several distinct readings on either side, a number on one side only or anything missing
mean another record, and a placeholder after the number's label («별첨 참조», «해당 없음», «N/A», «0000») is no
number (`extract.policy_number`); other document types have no record
identity); the document a rule compares the value with, the applicant's own claim in the application, another
record and lossy keys (counts, masked names and contacts, yes/no) never do. C-02 and C-03 also compare the typed
and the scanned readings of the insurance documents: the typed one decides only when both come from the same
record and agree; otherwise 판단 유보 (`guard: "scan"`) shows both («보험 증빙 대인 1인당 금액이 서로 다름 · 입력 1억 원
· 스캔 인식 5천만 원 · 원본과 대조해 판단하세요»). The same holds for every rule: a typed deciding value that a scanned
reading of the same key and document type contradicts is 판단 유보 «<항목> 입력 값과 스캔 인식 값이 서로 다름 · 입력 …
· 스캔 인식 … · 원본과 대조해 판단하세요» (`rules._disagreeing_scan`) instead of winning silently by its higher
confidence; readings are compared as the rules compare them (`rules.reading`, an earlier revision: only whitespace, dash and
tilde variants and middle-dot variants (· ㆍ ・) are folded, «중앙공원 잔디광장» = «중앙공원잔디광장», «1~3일차» = «1-3일차»;
punctuation next to a digit or inside a name or identifier is kept, «제1.2전시관» ≠ «제12전시관», and so is letter
case). For the setup plan, night programmes and qualifications a scanned reading of the SAME document that is
contained in the typed one on token boundaries agrees (`rules.contained`: no word and no number split, «22:3» is
no part of «22:30»), as when a scanned page repeats part of a typed list. Model items keep their own scan guard
(`model_judge`: a passage line from an OCR block or a block with OCR spans is tagged, and a value read by OCR stays
out of the prompt).

**Assertions** (D-02, an earlier revision: the default is inverted; an earlier revision: lead decisions J-1 to J-4; an earlier revision: K-1 to K-4; an earlier revision: A-1, A-2). «구청 협의»
counts as answered only from a WHOLE recognised answer in an unambiguous place (`rules.consult_statements`); everything
else is 판단 유보 «구청 협의 답을 확정하지 못함 · 원문 확인» quoting the statement. The label is a consultation act of
the example's party, the district office («구청장 승인», «구청 측과 협의», «구청장 동의», …; with up to two words between the party and the act noun,
J-3: «구청장 사전 승인 여부: 미승인» is a statement, so a «no» beside a «yes» holds the item; only «사전», «최종» and
«공식» there let the answer decide, any other word makes its yes or no other wording, `rules._BOUND_ACT`), a
parenthesis right after it, an optional done word and field suffix («완료 여부», «승인일», «협의 일자», «확인란», «결과»)
and another parenthesis, then a colon or the end of the line; any other words after the act make the line a
sentence, and a consultation named without the party («… 배치 협의 완료») is a statement in other words. A
parenthesis in the label is part of it when it holds another act («구청 협의(구청장 승인) 여부:»); (K-1,
`rules._aside`) one that holds an answer value or a mark («구청 협의(미완료)», «구청장 승인 여부(□ 예 ■ 아니오)», «(X)»)
makes the statement 판단 유보 whatever else answers it, and one that holds other words («구청장 승인(확인) 여부:») makes
an unanswered label 판단 유보 instead of «no answer» (with an answer, «구청장 승인(결재) 여부: 승인», the answer decides).
The answer's place: after the colon to the end of the line, together with the lines that continue it (a next line
continues it unless it opens a new item: a bullet or number, a «label:», another consultation). What follows a
non-empty answer can hold it (`rules._held`): a next line or block led by «-», «※» or «단» or indented
further, a «label:» line about the act, a remark or a field suffix alone («승인 예정일:», «비고:», «여부:» of a wrapped
label), and a following block that continues it («구청 협의: 완료» / «아님» as two blocks; its evidence and
OCR are shown). (K-2 c) every following line or block holds a colon answer except a «label:» line and a
section title, a bulleted or numbered one too («* 구청장 최종 결재는 행사 전 받을 예정», «ㅇ 회신 공문 미접수», «1) 최종 결재:
미완료»: a line numbered as a sub-item, «1)», «가)», «(1)», «(가)», «①», under a line not numbered as deeply holds
whatever it says, `rules._sub_item`); a blank line inside a block still ends the answer. By position (K-2 b,
`rules._following`) the following blocks are every block to the right on the same line, every horizontally
overlapping block within 1.5 line heights below (as before) and the nearest line of horizontally overlapping blocks
below in the same section at any distance (an earlier revision looked 1.5 line heights down only); page-number lines («- 1 -»,
«1 / 2») are skipped (an earlier revision took a «- 1 -» footer right below a line for a «-» note: the only reading an earlier revision drops),
and when nothing but a page number lies below, the first block of the next page follows. A «list» line numbered «N)» (kordoc emits sub-items so and `extract.layout_kind` promotes them to titles) and
a heading numbered deeper than the title of the line's section («가. 협의 내용» under «6. 구청 협의») are no section
titles for this purpose (`rules._sub_heading`, K-2 d). In a table (`rules._paired_cells`, `rules._option_cells`,
J-2): a row layout only when every cell after the answer is empty and the row below is empty or opens another
labelled row; a column layout only when nothing else stands in the answer's rows (so a header row of several fields
over their answers, «구청 협의 | 현장 책임자» / «완료 | 김민수», is held); an option row («예 | 아니오», «완료 | 미완료»)
only by box marks in its cells or one tick alone in the row below under one option; a check matrix (option headers in
a row above, «점검 항목 | 미완료 | 완료») only by one tick under one option; any text in a remarks («비고») row or column
holds every answer of the table. Since an earlier revision: a «label: answer» cell is held by a non-blank line after its answer in
the same cell and by a non-empty row below it that is no «label:» row (K-2 a, «구청장 승인: 완료» / «- 단, 최종 결재는
행사 전»); a lone tick paired by row is read only when the header above it (the nearest non-empty cell above that is
no tick) is a yes token or there is none, and an empty cell right of the label beside a tick elsewhere in the row is
ambiguous (K-4: «점검 항목 | 미이행 | 이행», «구분 | N | Y», «점검 항목 | 적합 | 부적합» / «구청장 승인 | | ○»). (the second
final review, A-1 and A-2): a check matrix is read only under its own header, the nearest row above that holds more
than marks (`rules._mark_row`; another header row between, «점검 항목 | 미이행 | 이행» under «점검 항목 | 완료 | 미완료»,
makes the place ambiguous), and a field about the act in the row below or a cell to the right of a table answer
(«승인 여부: 미승인», «결재: 미완료», «구청장 결재», `rules._act_field`; not a consultation statement of its own, which is
read on its own, and not «대표자 동의 여부», another item) holds that answer. An empty
answer stays empty: the next line, the next block (no positions), the block to the right on the same line within
150 pt (`rules.ANSWER_GAP_PT`) or the block on the immediately next line count only when the WHOLE candidate is an
answer token, a tick list of answer options or (for a «…일/일자» label) a date; a second block to the right on the same
line, at any distance, makes the place ambiguous (J-2); a section title never takes one. Kinds
(`rules.answer_kind`): yes = the whole answer is one affirmative token (`rules.YES_TOKENS`), or exactly one ticked
box on such an option, or one full date under a «…일/일자» label on or before the reference date
(`rules.reference_date`, J-4: the earliest of the document's own date, read only from a whole «작성일», «신청일» or
«제출일» label, also «작성일자», «작성 일자», «신청일자», «제출일자» (K-3; an earlier revision had dropped them), at the start
of a line or alone in a cell, not «결과보고서 제출일» or «참가 신청일», the application's, and the day the bundle was
received; a date read by OCR makes it undatable); no = one negative token (`rules.NO_TOKENS`) or one tick on such an
option; boxes with nothing ticked are no answer, but (K-1) a letter in brackets (« 예 (X) 아니오»), the
mask «●» beside an option («○ 예 ● 아니오») or a tick without an option («■») is 판단 유보. The item is 충족 when every
answered statement is yes, 보완 필요 «구청 협의 안 됨(…)» when every one is no, and 판단 유보 otherwise.
**Completion sentences** (lead decision J-1, replacing the word lists of I-1a; `rules._form_a`, `_form_b` for
the words, `rules._completion`, `_held` and `_section_holds` for the place): a text line (never a table cell) that the
reader leaves as other wording or as an unanswered label is yes only in one of these shapes, after one leading bullet
or number: (a) «ACT PREDICATE» or «ACT 및 <at most four neutral words> NOUN PREDICATE», where ACT is 구청(와/과/의)
협의, 구청장 승인 or 구청장 동의 with up to two of «사전», «최종», «공식» between the party word and the act noun, NOUN is
협의, 승인 or 동의 (the word right before the predicate), a neutral word is a Hangul word of two syllables or more that
is no act noun, predicate, answer token, «및» or plan word; (b) the only body line of a section whose heading is
exactly «[number] ACT», optionally followed by «결과» (no parenthesis, no other word), being PREDICATE, «협의
PREDICATE» or «승인 PREDICATE». PREDICATE is 완료, 완료함, 완료하였음, 완료했음; 협의함, 협의하였음 (of 협의); 승인 받음, 승인을
받음, 승인받음 (of 승인); 동의 받음 (of 동의); 득, 득함 directly after 승인; optionally one parenthesised full date on or
before the reference date and a final period. The evaluation set's «6. 구청 협의» / «□ 구청장 승인 및 현장 책임자 배치 협의
완료» is shape (a). The context holds such a line (판단 유보): the section title above it holds «계획», «일정», «추진»,
«예정» or «향후»; the next line or the following block is led by «-», «※» or «단», is indented further, is numbered as
a sub-item, or is no new heading and no «label:» line (a sentence, a bullet, a table; by position also a block to
its right on the same line, and the nearest block below at any distance, K-2 b);
another line of its section is led by «※» or «단» (also «- 단, …»), or by a tick («●», «V», «✓», «☑», «○»); a picture in its section
that the parse did not find to be decoration; a document whose lines are ticked («■ …») while this line is led by an
empty box; in a section whose heading names the act, a heading that says more than «[number] ACT [결과]»
(«6. 구청 협의(미완료)», «6. 구청과의 협의»: what the rest says of the act is not read), or any other body line or a
table (the line must be its only body line, as before); OCR in the line or its section's heading (scan guard). No sentence is no: a negative
sentence («구청 협의 미완료», «구청장 승인 받지 못함») is other wording (판단 유보). (K-1, an answered field is
never ignored) every body block of a section whose title names the act that yields no statement is such other
wording too, quoting its first line under the title (`rules._body_statement`): «6. 구청 협의» / «□ 미완료» (an earlier revision read it
as no, an earlier revision read nothing), «□ 협의 진행 중 (회신 대기)», «□ 승인 대기», a table of other words; so a yes elsewhere in
the bundle no longer settles 충족 beside them. Nothing about the consultation at all
stays 보완 필요 «구청 협의 내용 없음» (held when a searched document holds unread content). Usability cost: the
reader decides only on the declared shapes, so many ordinary phrasings are held (a dated completion «구청장 승인
완료(2026. 9. 1.)» and «구청장 승인 득» are yes; «6. 구청 협의» / «□ 구청장 결재 완료», «구청장 승인을 받았습니다.» and
«구청장의 승인을 받음» are held, and so is every negative sentence); no rule of the later rounds moved a line
towards a more definite verdict. Residual risks of J-1: a neutral word is
checked by its shape, so a negation inside it («미배치») or a verb in it is not seen; the plan-heading check reads
the nearest section title only (a nested heading under «4. 추진 계획» does not carry the plan word down). The full
list of what stays open, with what the reviewer does about each, is «Known limits» below.

**«Not found» is tri-state.** A finding that rests on something NOT being found — «… 없음» (보완 필요), a 충족
where the other document of a comparison gave no value (A-03, B-02 basis and second count, C-01) — is held
(`guard: "scan"`, «<finding> · <서류> 스캔·사진 부분 원문 확인») when a searched document holds OCR text, an OCR line
placed in no block (`ocr_unplaced`), or a page without any text (PDF and image files; `rules._unread_markers`; a
page the engine recorded empty, `blank_pages`, does not count), content the engine saw but did not read on any
page or in the document (`unread_json`, an earlier revision: «<finding> · <서류> 일부를 읽지 못함 · 원본 파일 확인», typed text on
the page or not), or could not be read at all («<finding> · <서류> 파일을 읽지 못함 · 원본 파일 확인»). A model «보완 필요» over an item's document types one of whose documents could not
be read is held the same way (`judge._unread_doc_hold`). A precondition (`applies_if`, C-05
`has_night_program` over the schedule and plan) that says «does not apply» is 판단 유보 «야간 프로그램 여부 원문
확인 · <why>» when a searched document is missing (`guard: "missing"`), unread (`"scan"`) or may sit in a merged
file (`"merged"`) (`rules.absence_doubt`).

**Merged files.** A finding that a document is missing (`Judgment.absent`) while a merged PDF seems to hold it
(`classify.merged_parts`) becomes 판단 유보 «<서류> 없음 · 합본 파일 <이름> <쪽>쪽에 있을 수 있음 · 원문 확인»
(`guard: "merged"`) citing that page; the opinion lists the document as «[확인 필요]», not as a request. Page
titles are masked before they are stored; a plan's own «세부 일정표» or «안전관리 계획서» page is a section of
the plan, not another document (only «행사일정표» or an attachment mark starts one).

**Reviewer overrides across a re-run** (`judge.carry_plan`, decided before the run is saved and saved with it;
`judge.finish_pending`): an override is kept only when the machine reading it was made against is unchanged:
verdict, guard, reason without the model probability (`judge.reason_core`: a probability change alone never
invalidates a decision), and the versioned key of what was judged (`deciding`, `v3:`): for rule items the
deciding values compared by value, plus the document identity (file hash, else id) of every part read by OCR and
of a merged-file hold (a replacement scan that reads the same is another original nobody compared); for model
items the whole model input (question, choices, supplied values, expanded passages with their OCR marks,
threshold) and the identity of documents whose passages hold OCR text (`model_judge.input_key`). A row judged
before an earlier revision (no `v3:` key) is compared on verdict, guard and reason, on the documents of its OCR evidence, and
on the documents and pages of all its evidence (without a key a model item's reason says nothing about
its passage), so an upgrade's re-read (same document rows) keeps decisions on an unchanged reading while a
superseding document drops them. Anything else drops the override, audits
`judgment.override_dropped` with codes (`old_machine`, `new_machine`, override verdict, `changed`), and sets
`reask` on the new row: the gate asks the reviewer again even when the new verdict is 충족 («redecide»), until a
new decision is recorded; the supplement diff lists such an item as still open «담당자 판단 다시 필요»
(`override_dropped`, `reask`) whatever its verdicts (also when the new verdict is 충족). A placeholder carries the
earlier reading in `machine_before` until it is decided; a result without a model verdict (a failed job,
leftovers of an earlier session) is another reading, so it drops the decision too.

What the fictional example case 2026-0731 is written to show:
1 mismatch (B-02, 180 participants vs staffing basis 150) · 1 supplement (C-02, insurance ends 10-17,
event 10-16..18) · 1 defer (C-05, night safety plan only in a scanned image, OCR text unreliable) · the other
items met. Missing document: qualification (교육 이수 확인서). After the supplement bundle: B-02 and C-02 resolve,
missing list becomes empty. Example case 2026-0802 is complete: every item met, C-05 «해당 없음».
The rule and check items of both cases are fixed by the code (the self-test and `tools/smoke_dist.py` pin them).
A-01, C-04 and C-05 are model items: what a given model file answers on them, and how often it holds an item
the papers support, is a measured result (`docs/EVALUATION.md`), not a property of the example.

Without a model server, model items are 판단 유보 with reason «판정 모델 미연결».

Model prompts put the parts a case's items share (choices, extracted values) before the item's own part
(`model_judge.build_messages(shared_first=True)`), and `llm.choose_letter_reusing` keeps that shared head in
llama-server's cache in one canonical form, so each item processes only its own part and still gets the same
probabilities whatever ran before (measurements: `docs/MODEL_BENCH.md`). This happens only
on the llama-server this program started (`--cache-ram 0`); elsewhere the calls are plain. Each model judgment
records how its probability was computed in `engine` (`native-reuse`, `chat` or `native`).

## Background judging of model items (model_queue.py)

On a CPU-only office PC the local model takes much longer per case (2-3 model items, ~1,000 prompt tokens each)
than parsing, OCR and rules together (figures: `docs/MODEL_BENCH.md`). So the app judges model items after the
case has opened.

- **Mode.** Off by default: library calls, `evaluate.py` and the tests are synchronous. The launcher
  (`__main__.register_queue_hooks`) turns it on unless `DOCASSIST_MODEL_BACKGROUND=0`; its start hook runs after
  the model server's autostart, its stop hook before the model server stops. With the mode off, the start hook
  `settle_leftovers` finishes rows an earlier session left pending as 판단 유보 «판정 도중 프로그램이 꺼져 모델이
  판정하지 못함 · 담당자 원문 확인» (nothing stays 판정 중 for ever; no model wait at start).
- **Accepting.** The queue accepts jobs only between `enable` and `disable`. A `submit` outside that is a
  no-op: the rows stay pending in the DB and the next `enable` queues them. `disable` sets the stop flag and
  then takes the store lock once; the worker's last «still live» check and its write run under that lock, so no
  write lands after `disable` returns (an answer that arrives later is dropped).
- **Phase 1, synchronous** (`judge.run_case`): rule items, `applies_if` and missing-document short cuts are
  decided as before. A model item that would ask the model gets a placeholder: 판단 유보, method `model`,
  reason «판정 모델이 판정하는 중», the evidence the model will read, `pending: true`. The run is saved and
  `model_queue.submit(case_id, run_id)` queues it.
- **Phase 2, one worker thread**, FIFO, one case at a time (the model server has one slot). A job stops as soon
  as it is no longer live: its run is not the case's latest, the case was cancelled, or the queue is stopping
  (checked before each model call and again before each write, under the store lock). the case's
  input revision must also still be the run's, checked under the same lock as the write: a result for documents
  being (or already) replaced is never published. When the input moved on and no new run replaced the job's run
  (a re-judgment that failed after it had started), its pending rows become 판단 유보 «판정 도중 서류나 판정 기준이
  바뀌어 모델이 판정하지 않음 · 다시 판정» (`superseded`; a carried reviewer decision stays with the reading it was
  made against, `machine_before`, for the next run), and the gate asks for «다시 판정». When what moved the input
  was a supplement or a re-judgment that failed (`model_queue.note_failure` records it in the case meta with the
  revision it left behind), the reason says so instead: «보완자료 반영이 실패해 모델이 판정하지 않음 · 보완자료를 다시
  넣거나 다시 판정» or «다시 판정이 실패해 모델이 판정하지 않음 · 다시 판정». While the model server
  is `starting` the worker waits (1 s poll, at most 15 min); once a job has waited out the limit, later jobs do
  not wait again for the same start of the server (until it has left the loading state or was started again),
  so N cases never cost N x 15 min. Each pending item goes through
  `judge.evaluate_item` (offline / not installed give the usual 판단 유보 reasons; one failing item never stops
  the others) and `judge.finish_pending` writes the result into the same row. A job that fails outside the
  per-item handler (context, criteria table, database) finishes its run's still-pending rows as 판단 유보
  «자동 판정을 마치지 못함 · 담당자 원문 확인» (same live checks). Such settling, and the leftover settling above,
  is not a model verdict (`finish_pending(..., decided=False)`): a carried override is kept, only
  `machine_before` goes. `enable` queues every case whose latest run still has pending items (program closed
  mid-way).
- **Cancel.** Every `pipeline.refresh_case` and `judge.run_case` starts with `model_queue.cancel(case_id)`: the
  case's queued jobs are dropped and the job in progress stops before its next model call or write. A new run
  replaces the old one, and a synchronous re-run (supplement, document type) then waits for at most the one
  model call already in flight, not for the rest of the old run. If the re-run fails, both functions call
  `model_queue.resume(case_id)` before re-raising: the latest run's pending items are queued again (the old run
  if nothing was saved; the new run if it was saved and a later step failed), so nothing stays 판정 중 for ever
  (an old run whose input revision the failed re-run had moved is closed as 판단 유보 naming the failed re-judgment,
  not answered, an earlier revision/an earlier revision). The supplement re-review cancels first, before it changes anything, then
  bumps the input revision and reads its «before» snapshot (placeholders included); a failure before its re-run
  gives the old run's job back, which closes the old rows naming the failed supplement.
- **Shared model client.** The model client serialises its calls (one llama-server slot). Interactive model
  calls (classify fallback, autofill fallback) wait behind a background item that is in flight (one item: a
  few seconds on the CPU).
- **Overrides.** A placeholder is not a machine verdict: `carry_plan` copies the previous override onto it
  with the previous machine verdict in `machine_before` (kept in the DB, so it survives a restart). When the
  model decides: same verdict -> override kept (helper key removed); different -> dropped and audited
  `judgment.override_dropped` (old_machine, new_machine, override). An override cannot be set on a pending item
  (409): there is no machine verdict to correct yet.
- **Counts.** `judge.summarize`: a placeholder without override is not a verdict and counts as `pending` (not
  as `defer`), so the verdict counts plus `pending` add up to `total`; a placeholder carrying an override counts
  with the override's verdict. `unfinished` counts every placeholder: the screen polls, and the opinion and the
  review-log export wait, while it is above 0.
- **Entry points.** Background: `POST /api/ingest` (and the inbox watcher, sample loading), `POST
  /api/cases/{id}/refresh`. Synchronous even in background mode (`refresh_case(..., background=False)`): the
  supplement re-review (`compare.py`, before/after diff) and the manual document type (`set_doctype`,
  kept-override count). In the supplement diff an item that was 판정 중 before has no «before» verdict: met
  after counts as met, otherwise it is still open (before label «판정 중»), never «resolved» or «new».
- **Opinion.** Draft, confirm and export answer 409 «판정 모델이 아직 판정하는 중입니다. 잠시 후 다시 누르세요.»
  while any item is unfinished. Each reads the judgments once and builds from that snapshot; confirm checks
  inside its locked step. If the export after a confirm has to wait, the confirm stands and the export reports
  the message as its error.

## Confirm gate (opinion.confirm_blockers)

Confirm refuses the latest draft, and the opinion view returns the same reasons as `confirm_gate: {ok,
blockers:[{code, message}]}` for the screen, in the order to fix them:
`busy` (409, a supplement, document type change or re-judgment of the case is running in another window:
«다른 창에서 보완자료 반영이나 다시 판정이 진행 중입니다. 끝난 뒤 화면을 새로 고치고 확정하세요.»; nothing else is
checked meanwhile), `pending`, `outdated` (409, the latest judgment run is missing, failed, was made by another
program version or with another criteria table, or the input changed after it: «이전 판이나 이전 기준표로 판정한
건입니다. 다시 판정한 뒤 확정하세요.»; the case screen and the gate offer «다시 판정», `POST
/api/cases/{id}/refresh`), `unverified` (409, documents whose re-read after an upgrade failed: «다시 읽지 못한 서류
1건(…)은 스캔·사진 부분을 확인하지 못했습니다. 원본과 대조한 뒤 «원문 대조 확인함»을 누르거나 …»; `POST
/api/cases/{id}/documents/verify`), `unreadable` (409, an earlier revision, documents the engine could not read at all: «읽지 못한
서류 1건(행사계획서.pdf)의 내용은 판정에 쓰지 못했습니다. … 원본 파일을 직접 확인하고 «원본 확인함»을 누른 뒤
확정하세요»; the same verify route). The two blockers name every file they acknowledge: the message lists all
of them, and the blocker carries them as `files` (with `docs`, their ids) and a `lead` text, under which the gate pane
lists the files, the first three shown and the rest behind «더 보기»; the opinion view carries the `input_rev` it was
drawn at. «원본 확인함» / «원문 대조 확인함» send exactly these ids and that revision (`judge.verify_documents`,
checked and written under the store lock): a request without documents acknowledges nothing (400 `no_docs`), one
without a revision is 400 `no_rev`, a replay whose documents are all already acknowledged (a double click, a second
window) is a 200 that changes nothing, an id that is not a current unverified or unreadable document is 409
`changed` «화면을 연 뒤 서류가 바뀌었습니다 …», a revision that moved while every named document is still open (a
re-judgment, no document change) is 409 `changed` «화면을 연 뒤 판정이 바뀌었습니다 …» (the screen reloads either
way), and a running supplement or re-judgment is 409 `busy`; refusals are audited `doc.verify_refused` with their
code. `undecided` (409, a machine
판단 유보 with no reviewer override: «판단 유보
2건(C-05 …)에 담당자 판단을 넣은 뒤 확정하세요…»), `redecide` (409, a re-run invalidated the reviewer's decision on
an item the machine now calls 충족, 불일치 or 보완 필요: «판정 근거가 바뀌어 담당자 판단을 다시 받아야 하는 항목 …»),
`stale` (409, a correction or re-judgment changed what the draft would say since the last generated draft:
«…«초안 다시 작성»으로 의견을 새로 만든 뒤 확정하세요»), `citation` (422, a cited page not found), `uncited`
(422, a request/check item cites no page; a finding that a document is missing or a scope-held item needs none,
and «(제출 서류 없음)» at the end of the text is accepted) and `reack` (409, reviewer text written against an
earlier input revision: «… «문구 확인함»을 누른 뒤 확정하세요»; `POST /api/cases/{id}/opinion/ack`). Messages are
Korean next steps; every refusal goes through `opinion._refuse` and is audited `opinion.confirm_refused` with its
codes (also `pending`, `no_opinion`, `not_latest`, `changed`). The freshness check and the snapshot happen in
confirm's locked step.

What the reviewer saw is what gets confirmed: `GET /api/cases/{id}` and the opinion view carry `seen`
(`judge.seen_key`: the latest run, the input revision and every row's verdict, reason, guard, evidence pages and
reviewer decision). The opinion pane sends the `seen` of the data it shows with «확정» and «문구 확인함»; inside the
locked step a different (or missing) one is refused with «화면을 연 뒤 판정이 바뀌었습니다. 새로 고친 화면을 확인한 뒤
확정하세요.» (code `changed`, audited), and the screen reloads the case. Both requests must also name the opinion
version the screen shows (400 `no_version` without it; another version is 409 `not_latest`, for «문구
확인함» too audited `opinion.ack_refused`), so a fingerprint
of unchanged judgments taken with an older version never confirms a newer text nobody displayed. «수정» (PUT) and
a draft a screen asks for are refused with code `busy` while another operation changes the case: text written
then would carry the revision that operation publishes.

Items the reviewer added or edited record `by: "reviewer"` and the input revision they were written against
(`rev`); notes carry theirs through every redraft. A redraft («초안 다시 작성» or after a supplement) keeps the
reviewer's notes and the «[보완 확인]» items the current judgments still bear out. Staleness compares the
generated request/check items only. A confirmed version is immutable: its HWPX/PDF are rendered from
`snapshot_json` (no current judgment is read, so it does not wait for the model), a later export of it reserves a
new name atomically (the HWPX file is created exclusively before rendering; a time suffix,
`…_v1_20261102-153000.hwpx`, then a counter), never overwriting, and «확정» again does nothing new. In its item
table a row the reviewer decided reads «충족 | 담당자 판단: <note> · 기계 판정 판단 유보: <machine reason>»; a machine
row states its reason only. A version confirmed by an earlier revision has a snapshot without the note: its row reads «담당자
판단: 판정 기록이 없는 확정본: 담당자 사유는 확정 당시 파일에 있음 · 기계 판정 …» instead of claiming none was written.
A version confirmed before an earlier revision has no snapshot: its export states that the record
is missing instead of showing later judgments. The self-test and `tools/smoke_dist.py` record a reviewer decision (kept 판단 유보, with a note) before
they draft and confirm 2026-0731.
- **Review-log export** (`GET /api/eval/export`): 409 while any case has unfinished items; each item carries
  `pending`. `tools/offline_check.py` (real app) and `selftest._workflow` read counts only after every item of
  the case is decided (poll, 600 s limit).
- **Screen.** A pending row shows the neutral chip «판정 중» and its reason; the summary line adds «모델 판정 중
  n건». `review.js` polls `GET /api/cases/{id}` every 2 s while any item is pending and replaces changed rows
  in place (scroll position, open override form and evidence view stay); event `judgments:update` updates the
  opinion pane, whose draft button reads «모델 판정이 끝나면 초안을 만들 수 있습니다» until all are decided.
  An evidence view opened from an item shows that item's current judgment («판정 중» while pending): refreshed
  by the same polling, and rebuilt from the current judgments whenever the view is drawn again (e.g. the full
  redraw after a new run). The home list shows «판정 중» and reloads every 3 s while a listed case has
  unfinished items.

## API contract

All `/api/*` need the token (cookie `da_token` or header `X-DA-Token`). Host must be loopback.

Core (foundation):
- `GET /api/health`, `GET /api/criteria` (the table in force, as loaded; the built-in example carries
  `example: true`), `GET /api/audit?case_id=`
- `GET /api/cases` -> list with `summary` (verdict counts + `pending`, `unfinished`) and `missing_count`
- `POST /api/ingest[?dedupe=1]` (multipart `files`) -> `{case_ids, pending, existing, unread, model}` (`pending`: model items
  still to be judged; `existing`, with `dedupe=1` as the screen sends it: cases already on the list whose papers are exactly
  these files, so no second case was made; `unread`: files of a group of which nothing could be read, which makes no case, and when that
  is all there is the answer is 422 naming them; `model`: whether a judgment model is connected, so the screen
  never promises results that will not come)
- `DELETE /api/cases/{id}` -> the case leaves the list with its rows and stored copies (`pipeline.delete_case`;
  exported opinion files stay; one audit line `case.deleted`; 409 `busy` while the case is being changed)
- The mark of a case follows the table it was JUDGED with (`judge.judged_with`: the run's fingerprint against the
  table in force and against the built-in example): `criteria.example` of the case payload, `example` and
  `criteria_changed` of the opinion view, and `rejudge` in the case list (judged with another table, not confirmed).
- `POST /api/cases/{id}/supplement` refuses (409 `other_case`) an upload whose folder, file or archive names
  carry case numbers of which none is this case's.
- `GET /api/cases/{id}` -> `{case, documents[], missing_docs[], fields[], judgments[], summary, scope, criteria,
  freshness, seen, unverified[], unreadable[]}` (documents carry `parts`; fields `ocr`; judgments `guard`,
  `deciding`, `reask`; evidence `ocr`; a missing document that a merged file seems to hold carries `in_file` and
  `page`; `criteria` is `{id, title, example}` of the table in force now, null when it cannot be loaded)
- `POST /api/cases/{id}/documents/verify` `{doc_ids, rev}` -> the reviewer compared the unverified documents the
  gate named with their originals («원문 대조 확인함») or read the unreadable ones in their original files («원본
  확인함»), audited `doc.provenance_verified` with ids; `doc_ids` and `rev` are the gate blocker's `docs` and the
  opinion view's `input_rev` (missing -> 400 `no_docs` / `no_rev`; a moved revision or an id that is not a
  current unverified or unreadable document -> 409 `changed`; another operation running -> 409 `busy`; an earlier revision: a
  replay of documents already acknowledged -> 200 with `verified` empty)
- `POST /api/cases/{id}/refresh` -> recompute missing/extract/index/judge (model items follow the background mode)
- `GET /api/docs/{doc_id}/pages` -> `{document, pages:[{page, blocks:[{id, seq, kind, text, table, bbox, ocr,
  ocr_spans}]}]}` (`ocr`: the block was read by OCR or holds OCR spans; the viewer underlines `ocr_spans`, an earlier revision;
  the offsets are code points of `text`, as Python counts them; the browser converts them)
- `GET /api/docs/{doc_id}/file` -> original copy

The other route modules add: `/api/search`, `/api/judgments/{id}/override`,
`/api/watch`, `/api/model/*`, `/api/cases/{id}/opinion*` (`…/opinion/ack`: «문구 확인함»; confirm and ack take `seen`
and a required `version`, and answer refusals as `{error, code}`), `/api/cases/{id}/supplement`,
`/api/autofill/*`, `/mock/*`, `/api/app/*` (`load-samples[?first=1]`, `first-use` GET/POST: the first-use card,
remembered in `app_settings`; POST takes a JSON boolean only), `/api/packs*` (criteria packs: «Criteria packs»
below). `GET /api/cases/{id}` also returns `freshness`
(`judge.freshness`); `POST /api/cases/{id}/refresh` is «다시 판정».

Routes by module (the paths carry no word of any example and are stable):

| Module | Routes |
|---|---|
| `routes_core.py` | `GET /api/health`, `/api/criteria`, `/api/audit`, `/api/cases`, `/api/cases/{id}`, `/api/docs/{doc_id}/pages`, `/api/docs/{doc_id}/file`; `POST /api/ingest`, `/api/cases/{id}/refresh`, `/api/cases/{id}/documents/verify` |
| `routes_review.py` | `GET /api/review/vocab`, `/api/search`, `/api/index/stats`, `/api/watch`; `POST /api/watch`, `/api/docs/{doc_id}/doctype`, `/api/judgments/{jid}/override` |
| `routes_opinion.py` | `GET /api/cases/{id}/opinion`, `/api/cases/{id}/opinion/files/{name}`, `/api/cases/{id}/supplements`, `/api/model/status`; `POST /api/cases/{id}/opinion/draft`, `…/confirm`, `…/ack`, `…/export`, `/api/cases/{id}/supplement`, `/api/model/start`, `/api/model/stop`; `PUT /api/cases/{id}/opinion` |
| `routes_packs.py` | `/api/packs*` («Criteria packs» below) |
| `routes_app.py` | `GET /api/app/info`, `/api/app/first-use`; `POST /api/app/first-use`, `/api/app/load-samples`, `/api/app/quit` |
| `routes_net.py` | `GET /api/netguard` (refused outside connections), `POST /api/netguard/probe` (the self-test's deliberate attempts) |
| `routes_eval.py` | `GET /api/eval/reviewer`, `/api/eval/export`; `POST /api/eval/reviewer`, `/api/cases/{id}/review/beat` |
| `routes_autofill.py` | `GET /api/autofill/cases`, `/api/autofill/cases/{id}`, `/api/autofill/fieldmaps`, `/api/autofill/files/{doc_id}`, `/api/autofill/log`; `POST /api/autofill/match`, `/api/autofill/log`, `/api/autofill/pair-code`, `/pair`; `GET /mock/apply` (the fictional application form) |

`GET /api/review/vocab` is the one place the screens take the example's words from: `field_keys` (`{key: {label,
kind, unit}}`; `unit` is what the screens print after a number: 명, 원, 개 or empty), `doc_order` (the order papers
are listed in), `doc_types` (`{code, label, tag}`), `verdicts` and `ocr_mark`. No script holds a paper name, a field
label or a unit of its own.

## Web UI

`core.js` owns the shell (API access, event bus, views and routing) and calls registered renderers:
`DA.registerPane("docs"|"main"|"opinion", {render(node, ctx)})` for the three detail panes and
`DA.registerView("summary"|"packs", {render(node, ctx)})` for whole views, `ctx={caseId, data, step, mode,
refresh}`. Events: `case:loaded`, `step`, `mode` (`summary` | `detail`), `doc:open {docId, page, blockId}`,
`judgments:update`. Helpers: `DA.api`, `DA.toast`, `DA.esc`, `DA.verdictLabel`, `DA.verdictOf` (honours override),
`DA.summaryText`.

Four views, one `<main>` each:

| View | Script | What it shows |
|---|---|---|
| home | `core.js`, `app.js`, `eval.js`, `pairing.js` | two numbered cards, «1 기준 문서 넣기» (the standard in force on one line; the text button opens «검토 기준» with its drop zone focused, and a standards file dropped on the card is read there) and «2 검토할 서류 넣기» (the drop zone, «파일 선택», and «예시 서류로 써 보기» while the example standard is in force); the list of cases; the expert parts behind «자세히» |
| process | `core.js` | the stage shown while a dropped bundle is sorted and judged: the five steps (자동 분류, 문서 추출, 근거 색인, 기준 판정, 의견 초안); a refused upload says what to do next |
| case | `summary.js` (landing), `review.js`, `opinion.js` | the summary first: how many items need a look, four count tiles that filter the list, the missing papers, per item its reason, «근거 보기» and the reviewer's decision in place; the step bar opens the three detail panes (papers, extraction and judgment table, opinion) drawn from the same data |
| packs | `packs.js` | «검토 기준»: the drop zone for standards documents, the check items drawn from them with their source clause, the edit form, «이 기준으로 검토하기» |

Design tokens (`css/base.css`): canvas `#F5F7FB`, card `#FFFFFF`, surface `#EEF2F8`, line `#E1E6EF`, text
`#111A3A`, muted `#5B6787`, accent `#2563EB`; verdict colours met `#16A34A`, mismatch `#DC2626`, supplement
`#D97706`, defer `#7C3AED`. Verdict chips: `.chip.met|mismatch|supplement|defer|missing`. No decorative emoji
anywhere. Simple mode first: every screen has exactly one filled button (`.btn.primary`; confirmations inside a
form use the tinted `.btn.tone`), and the expert parts stay behind «자세히». The browser tests assert the count of
filled buttons per screen state (`tests/test_home_steps_ui.py`). Pictures of every screen: `docs/screens/`.

Additions: the OCR mark `.ocr-mark` «스캔 인식» (`DA.ocrMark`, vocabulary `ocr_mark`) on values,
evidence links and blocks read from a scan or photo; the case banner `#case-banner` (scope message); the
confirm gate above the opinion buttons (`.op-foot .op-gate`, the confirm button waits); the first-use card
(`app.js`, top of the home view, one primary action «가상 사례 불러오기» that opens 2026-0731, a legend built from
the vocabulary, «닫기»; the top-bar link «처음 사용 안내» shows it again).

Additions: the case banner also shows an outdated case (`freshness`) with the button «다시 판정»
(`DA.rejudge`); the gate's `outdated` and `reack` lines carry «다시 판정» and «문구 확인함»; reviewer text that needs
re-acknowledgement is marked in the opinion; the judgment table labels the guards `missing` («찾을 서류 없음») and
`merged` («합본 파일 확인 필요»); the supplement diff marks a dropped decision «담당자 판단 다시 필요». Practice
cases (source «가상 사례 · …») stay out of the reviewer-comparison export and analysis.

Additions: the opinion pane sends `seen` with «확정» and «문구 확인함» and reloads the case when the server
answers `changed` or `busy` (`DA.api` errors carry `code` and `status`); the gate's `unverified` line carries
«원문 대조 확인함»; a judgment row whose decision a re-run dropped shows «담당자 판단 다시 필요»; an override refused
because the row was replaced, the case is outdated or another window is changing it reloads the case. An
override is accepted only on the latest run's row of a current case and never while another operation runs.

Additions: the document viewer underlines the part of a block read by OCR (`.rv-ocrspan`, from the
block's `ocr_spans`, also inside table cells) and marks such blocks with «스캔 인식»; the gate's `unreadable` line
carries «원본 확인함»; the supplement diff marks every item that needs a new reviewer decision («담당자 판단 다시
필요», `override_dropped` or `reask`), also when the new verdict is 충족; «수정» saves and drafts refused with `busy`
reload the case (the edit text stays).

Additions: `text.js` (loaded after `core.js` as `DA.text`; the tests execute the same file in node) holds
the pure helpers the panes share: `markRanges` and `cellSpans` mark a block in the document viewer, converting the
server's code-point OCR offsets to the UTF-16 offsets of JavaScript strings (an emoji or a CJK Extension B character
is two units) for text blocks and table cells (cells stripped as Python strips them); `verifyBody` builds the
request of «원본 확인함» / «원문 대조 확인함»: the documents of that gate line and the view's `input_rev`. A refusal
with code `not_latest` reloads the case like `changed` and `busy`. the gate pane lists the files of these
two lines under their `lead` text (the first three shown, the rest behind «더 보기»), so the button acknowledges only
files the screen names; a replay that records nothing new says so.

## Criteria packs

Standards are revised and differ from one office to the next. A criteria pack (기준 묶음) is how the tool
takes a user's own standard: the user drops the standards documents into the program, looks over the check items
drawn from them, and applies them with one button: no code change, no rebuild, no file leaves the PC. This is step 1
of the home screen («1 기준 문서 넣기»).

**Storage** (`criteria_pack.py`). `<home>/criteria_packs/<pk_…>/` holds `table.yaml` (the criteria-table schema plus
the fields below), `sources/` (copies of the files as dropped; originals untouched) and `pack.json` (`{id, title,
created_at, updated_at, sources: [{name, sha256, pages}], applied_at, problems}`). The active pack is remembered in
`app_settings` (`criteria_pack`). A data folder without a `criteria_packs` folder never reads the setting.

**Which table the judge uses** (`judge.criteria_path`): the active pack's `table.yaml`, else `<home>/criteria/<file>`,
else the built-in table; an explicit file name skips the pack. With no pack applied the built-in example table
judges (reverting to it gives its results again, `tests/test_pack_judge.py`).
The run's fingerprint covers the table file, so applying, editing or reverting makes cases judged with another table
«다시 판정» (`judge.freshness`, why `criteria`). A pack table is validated when it is loaded and before it is
written or applied (`judge.check_table`); its messages send the reviewer to the criteria screen (`judge.PACK_NEXT`).
An applied pack whose folder went missing stops judging with `judge.PACK_GONE_MSG` instead of silently judging with
another table; «예시 기준으로 되돌리기» always works.

**Table fields** (all optional; existing tables stay valid): per item `enabled: false` (left out of the table the
judge uses: not judged, not in the opinion), `reviewed: false` (the judgment carries `unreviewed: true`, «검수 전»),
`source: {file, page, text}` («기준 원문»), `method: check` with `check` and `params` (below), `topic`, `request`;
per table `doc_names: {key: {label, keywords}}` (papers beside the eight built-in document types, found by file name or
first-page title, `classify.name_match`) and `pack_id`. `required_docs` may list built-in types or `doc_names` keys.
A named paper is asked for (case `missing_docs`, `classify.missing_docs`) when `required_docs` lists it or an item in
use names it (`checks.required_names`); its missing entry carries its key as `doc_type` and its label.

**Declarative checks** (`checks.py`, `method: check`): `doc_present {doc}`, `text_present {any, all, docs}`,
`number_at_least` / `number_at_most {label, value, unit (명 원 시간 일 회 %), docs}`, `ratio_at_least {of, per,
per_count, docs}`. Each goes through the rules' guards: the scan guard (a value or text read from a scan never settles a
verdict; a typed value contradicted by a scanned reading is held showing both), «not found is tri-state» (a «… 없음»
over a searched document with scanned text, a page without text, content the engine did not read, or a file it could
not read is 판단 유보, `rules._unread_markers`), and the merged-file hold (`absent` → `judge._merged_hold`; a named
paper whose title stands in the first lines of a later page of a file → guard `merged`, for every item that searches
it). A number belongs to its label when it directly follows it on the same line, or in the label's cell or the cells
to its right in the same table row read as one line (`checks.read_after`): only punctuation, a particle or a bracket
without a number of that unit may stand between; the value may carry a particle («60명으로»); money is read by position
(«2천5백만 원»), a bare table number takes the unit the table states («(만원)», «단위: 천원»). No value there (other
words between, «1인당», «50명당», a date where days are asked) is 판단 유보 «… 값을 찾지 못함 · 원문 확인»; a range, an
estimate, a smaller unit after the value or a second different number without its own label is 판단 유보 «… 값을 하나로
정하지 못함»; different values on different lines «… 값이 서로 다름». `text_present` words found in a line that negates
them («미실시», «□ 예 ■ 아니오») are 판단 유보. A named paper «not found» while the case holds content nobody read (an
unreadable file, a page without text, scanned text, partly read content) is held, for every item that searches it.
Check judgments carry `method: rule` (code-decided). Invalid params are a `CriteriaError` at load time with a Korean
next step (`checks.problem`).

**Decisions and the table they were made under** (review round 1). A judgment of a pack carries `defn`
(`judge.item_key`: the table id and the item's defining fields); a reviewer decision carries onto a re-run only when
it is unchanged (`basis_changes` «criteria»), so it never moves onto another table's item of the same id or survives
an edit of its item. The background worker writes a model answer only while the table in use is the one the run
recorded (`model_queue._same_table`), and a supplement is refused until the case was judged with the current pack
(`compare.CRITERIA_CHANGED_MSG`). The built-in table carries no `defn`: its decisions carry by the rules above.

**Drawing items** (`criteria_pack.build_draft`). Files are read with the case-document engine (`kordoc_bridge.parse_many`;
`.xlsx` by a small reader in the module, `.csv`, `.txt`/`.md`; a `.yaml` criteria table is taken as is once its
shapes are checked (`_base_problem`: a wrong one is refused naming the item) and its text masked). In order of
trust: (a) criteria tables (a header row with an item column; 영역/구분, 근거/조항, 확인 방법, 제출 서류, 기준값 read when
present; merged or empty area cells carry down), (b) numbered clauses and bullets with an obligation word under a heading
that reads like standards (기준, 확인 사항, 요건, an article «제N조», or a document title saying so; an article's title
names the area), (c) the spreadsheet template (`GET /api/packs/template`, columns 영역, 근거, 확인 항목, 확인 방법 (AI
판단 / 내용 있음 / 서류 있음 / 숫자 기준), 찾을 말, 기준값, 관련 서류; read deterministically). Each item: an id of area
letter and number (a clause read again keeps its earlier id), a title shortened to a noun phrase of at most 28
characters (template rows keep the title as written), `basis` «<file> <조·항 or 쪽>», `source` (text at most 400
characters), a model question «제출 서류에서 다음 기준이 확인되는가? <clause>» with up to five key words, and a proposed
check when the clause states a number and unit («50명당 1명» → `ratio_at_least`, «1억 원 이상» → `number_at_least`,
«5일 이내» → `number_at_most`; «초과», «미만», a condition, a deadline, a prohibition, an alternative or several number
phrases stay model questions with a problem entry, `_number_plan`) or names a paper to submit (→ `doc_present`, a built-in
type when its words name one, else a `doc_names` entry). Every drawn item starts `reviewed: false`; an item written by
hand on the screen starts reviewed. What was not understood is listed in `problems` (a table without an item column, a
page without text, a scanned page «스캔 문서는 글자 인식 결과라 항목을 직접 확인하세요», unread parts, an unreadable or
unsupported file, a template row that fell back to a model question). Standards text is masked for contact data only
(`pii.mask_contacts`: «구청장 승인» is a rule, not a person) and is data, never instructions. The optional model polish of
titles is not built (the draft is usable without it).

**Opinion and gate.** A pack item uses its own `topic` / `request`, else its title and «<제목> 확인 자료» (a
`doc_present` item asks for the paper by name); the built-in topic and request texts are never used for a pack, whose
ids («A-01» too) mean other items. A missing named paper that a `doc_present` request already asks for is not merged in
a second time. Confirm-gate blocker `unreviewed_criteria` (409, after `redecide`): a settled machine verdict (충족, 불일치,
보완 필요) on an item nobody has reviewed, without a reviewer decision: «검수 전 기준 N건(…) · «검토 기준» 화면에서
확인하세요. …». It clears after «검수 완료» and «다시 판정», or with a reviewer decision on the item; a 판단 유보 is already
«undecided».

**API** (`routes_packs.py`, token and loopback as every `/api/*`): `GET/POST /api/packs`, `GET /api/packs/template`,
`GET /api/packs/{id}` (`builtin`: the read-only table without a pack), `PUT/DELETE /api/packs/{id}/items/{item_id}`,
`POST /api/packs/{id}/items`, `POST /api/packs/{id}/review-all`, `POST /api/packs/{id}/apply` (`builtin` reverts;
`{active, outdated_cases, unreviewed}`), `DELETE /api/packs/{id}` (not the active one), `GET /api/packs/{id}/export`.
Refusals are `{error, code}` (`not_found`, `read_only`, `invalid`, `active`, `empty`, `unreadable`). Every change is
audited (`pack.created`, `pack.item_changed`, `pack.applied`, `pack.deleted`) with pack and item ids, change codes,
field names and counts only (`store.AUDIT_FIELDS`, `models.PACK_CHANGES`, `models.PACK_ITEM_FIELDS`).

**Limits.** Variant scope (`applies_to`, `type_specific`) is not drawn from documents: a drawn pack applies to
every case until such fields are written into an imported table. Numbers are read on one line or one table row only
(a value under its column header is not found: 판단 유보). Clause reading is pattern-based: titles, labels and check
proposals are drafts for a person to review, which is why every drawn item starts «검수 전» and the gate holds a
confirmation on them.

## Known limits

**The example's words live in the code.** A user's own standard is judged through the declarative checks and
model questions of a criteria pack, which read their words from the pack. The built-in rules, the variant guard
(«야외형», «일반단체», …: `extract.TYPE_FAMILY`, `GROUP_FAMILY`, `judge.case_scope`) and the consultation reader of
D-02 («구청», «구청장»: `rules.consult_statements`) belong to the built-in example and hold its words as constants.
Reading variant words and party words from the table is not built: a pack cannot declare its own variants or its
own consulted party, and `applies_to` only works with the example's type and group words.

**The consultation reader (D-02).** It was hardened over several adversarial review rounds (lead decisions J-1 to
J-9, K-1 to K-4, A-1 and A-2; `tests/test_d12g_d02.py`, `tests/test_d12h_d02.py`, `tests/test_d12i_d02.py`). What
follows stays open. Each item can still put a settled
verdict on screen that the documents do not support, mostly a 충족 of D-02 (구청 협의 · 현장 책임자), so the reviewer does
what the right-hand column says. D-02 shows the line it decided on in its evidence; «원문 보기» opens the page.

| # | Limit | Example | What the reviewer does |
|---|---|---|---|
| K1 | A completion sentence followed by a «label:» line whose label is no act noun stays 충족 (J-1: «label:» lines do not hold; only labels about the act, «비고:» and a wrapped field suffix do; in a table, a «결재:» or other act field row or cell holds, A-2) | «□ 구청장 승인 완료» / «결재: 행사 전 예정», «일시: 추후 확정», «회신: 미접수» | On an D-02 충족 from a sentence, read the lines right after it; a sign-off, date or reply line that says «예정», «미접수» or «추후» means 판단 유보: correct the verdict |
| K2 | Plan words are read only in the section title, not in a lead-in sentence or in the other items of a status list | «6. 사전 준비» / «다음 사항은 행사 전까지 완료할 예정임.» / «□ 구청장 승인 완료»; «□ 보험 가입 예정» / «□ 구청장 승인 완료» | When the consultation line stands in a checklist, read the sentence above the list and its other items |
| K3 | Words in the neutral slot of «ACT 및 … 협의 완료» are checked by shape only: time words and negations inside a word are not seen | «구청장 승인 및 차주 협의 완료», «… 추후 …», «구청 협의 및 내일 구청장 동의 완료», «… 미배치 …» | Read the words between «및» and the predicate of an D-02 충족 sentence |
| K4 | Tick conventions the reader does not know leave an unticked line looking answered | «○ 구청장 승인 완료» in its own section while another section ticks with «●»; a lower-case «v» tick; ticks only inside a table | In a ticked checklist, check that the consultation line itself is ticked |
| K5 | The decoration «band» of a picture (J-6) is its membership in an HWPX header or footer, not a position on the page; `kordoc_bridge.DECORATION_BAND` (12%) is not used | a header picture anchored mid-page counts as header decoration when it is small (under 200 px and 2% of the page in every use) or repeated | Negligible on its own; if a header or footer of an HWPX holds a picture with text, open the original before relying on a «… 없음» finding |
| K6 | The revision words «(n)» and «v<n>» (J-5) also match a browser's duplicate-download name, so a different document of the same name is superseded | «보험증권.pdf» and «보험증권 (1).pdf» of two different policies | In the supplement comparison, check that a superseded «(1)» file is really a revision of the same document |
| K7 | Audit name fields are kept by shape (J-9): an ASCII «…Error» name, a name of letters and spaces, a file name with words | «ParticipantHasRareConditionError»; a reviewer name field; «홍길동_건강정보.pdf» as a file name | Do not put personal data in file names or reviewer names; the program never writes other values there, so only old or edited rows are affected |
| K8 | D-02 holds many plain phrasings (usability cost of J-1): only the declared shapes decide; negative sentences are 판단 유보 | «구청장 승인을 받았습니다.», «구청장의 승인을 받음», «구청 협의: 하지 않음» are 판단 유보 | Expect 판단 유보 on D-02 for real plans; read the quoted line and record the decision |
| R1 | An empty label answered in other words on a bulleted next line stays unanswered (a bullet opens a new item, I-1), so a yes elsewhere settles 충족 | «구청장 승인 여부:» / «□ 승인 받지 못함» | On an D-02 충족, look for an empty consultation field and the line under it |
| R2 | Words in a label's parenthesis do not hold an answer (K-1 makes them hold only an unanswered label; answer values and marks there hold any answer) | «구청장 승인일(예정): 2026. 9. 1.» is 충족 when the date is not after the reference date | Read the label of a dated consultation answer |
| R3 | Declared word lists stay as decided (J-1 to J-9): no other act phrasings («구청 측과 협의», «구청장의 승인»), predicates («완료됨», «…습니다», «마침»), modifier «정식», plan words «목표», «(안)», qualifying labels «일시», «날짜», «결재», remark headers «특이사항», «참고», «메모», «기타», J-5 words «최종본», «재제출본», «수정안», «v2.1», J-8 exclusions «가족사항», «개인적» | (see the tests named above) | Over-holds and fewer supersessions only, except the plan words and qualifying labels (K1, K2): read the section around an D-02 충족 |
| R4 | The plan-heading check reads the nearest section title only | a nested heading under «4. 추진 계획» does not carry the plan word down | Read the headings above an D-02 충족 sentence |
| R5 | What an earlier revision hold more (the safe direction, a usability cost): any non-blank line after the answer in its table cell; another consultation sentence right after a colon answer; a lone tick under a header that is no yes token («확인», «이행»); an unanswered label with words in its parenthesis («구청장 승인 완료(붙임 참조)») beside a yes elsewhere; a check matrix with any row of words (not only marks) between the answer row and its header; a field about the act («동의서 제출:», «협의회:») below or beside a table answer | «구청 협의: 완료» / «구청장 승인 완료» is 판단 유보 | Decide these 판단 유보 items from the quoted lines |

The evaluation set states the consultation in one shape only (the section «6. 구청 협의» over the single line «□ 구청장
승인 및 현장 책임자 배치 협의 완료»), so none of these limits shows in its numbers; they are covered by the tests
(`tests/test_d12g_d02.py`, `tests/test_d12h_d02.py`).

## Engines and licenses

| Part | Use | License |
|---|---|---|
| kordoc 4.22.16 | parse/generate/render/compare/redact, as-is via CLI | MIT (keep NOTICE) |
| FastAPI, uvicorn, python-multipart, PyYAML, watchdog, httpx | server | MIT/BSD/Apache |
| SQLite FTS5 (trigram) | lexical index | public domain |
| llama.cpp `llama-server` | local model server (OpenAI-compatible, json_schema, logprobs) | MIT |
| PyMuPDF | **samples only** (fictional PDFs). Never bundled into the product | AGPL-3.0 |
| Docufinder (Anything) | method benchmark only, no code | BSL 1.1 |
