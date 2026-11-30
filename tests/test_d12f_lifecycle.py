"""D12 review fixes, round 6, records and acknowledgements. Each test reproduces a finding of the adversarial
confirmation reviews of the code (reviewer A 4 and residual 6, reviewer B and residual 6; probes a1, h1) and checks
a nearby case it must not break. Fictional data only.

  I-5  audit values are checked against their vocabularies (verdicts, guards, codes, change reasons), ids by their own
       formats, name fields only in file-name or short-source shapes; migration v4; the static test checks the values
       of every literal audit call and derives the expanded keys and the vocabularies from the code
  I-8  «원본 확인함» names every file it acknowledges; a replay is a 200 no-op; a revision-only change says the judgment
       changed
"""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path

import pytest

from docassist import judge, llm, models, store
from docassist import opinion  # noqa: F401 - registers the opinion tables before the data folder is made

from .d12b_util import audits, codes, insurance_case, use_table
from .test_s2a_llm import offline_client

PKG = Path(store.__file__).parent
ROOT = PKG.parent


@pytest.fixture(autouse=True)
def _no_model(monkeypatch):
    monkeypatch.setattr(llm, "_override", offline_client())


# ---- I-5: values against their vocabularies (reviewer A 4; probe a1) ---------------------------------------------------

PARTICIPANT = "ParticipantHasRareCondition"   # reviewer A 4: narrative written in a code-shaped spelling


@pytest.mark.parametrize("action, detail, kept", [
    ("judgment.override", {"verdict": PARTICIPANT, "judgment_id": 3}, {"judgment_id": 3}),
    ("judgment.override", {"verdict": "met", "guard": PARTICIPANT, "judgment_id": 3}, {"verdict": "met", "judgment_id": 3}),
    ("judgment.override_dropped", {"override": {"verdict": PARTICIPANT}, "changed": ["reason"]},
     {"override": {}, "changed": ["reason"]}),
    ("judgment.override_dropped", {"changed": ["reason", PARTICIPANT]}, {}),
    ("opinion.confirm_refused", {"reasons": [PARTICIPANT]}, {}),
    ("doc.verify_refused", {"reasons": ["busy", PARTICIPANT]}, {}),
    ("doc.doctype", {"previous": PARTICIPANT, "doc_type": "plan", "filename": "행사계획서.hwpx"},
     {"doc_type": "plan", "filename": "행사계획서.hwpx"}),
    ("doc.reread_failed", {"code": PARTICIPANT, "docs": ["d_0123456789ab"]}, {"docs": ["d_0123456789ab"]}),
    ("doc.provenance_verified", {"docs": [PARTICIPANT]}, {}),
    ("opinion.confirmed", {"items": 3, "run_id": PARTICIPANT}, {"items": 3}),
    ("opinion.drafted", {"kind": PARTICIPANT, "items": 2}, {"items": 2}),
    ("model.start", {"state": PARTICIPANT}, {}),
    ("error", {"kind": PARTICIPANT}, {}),                         # not an exception class name
    ("autofill.pair_refused", {"reason": PARTICIPANT}, {}),
    ("autofill.fill", {"batch": PARTICIPANT, "entries": 2}, {"entries": 2}),
    ("net.blocked", {"kind": PARTICIPANT, "source": "python", "caller": "참가자 기록", "at": "어제"}, {"source": "python"}),
    # name fields: a file name or a short source name, never a sentence
    ("case.created", {"source": "참가자가 희귀질환이 있어 별도 관리가 필요함: 원문 참조", "files": 3}, {"files": 3}),
    ("doc.doctype", {"doc_type": "plan", "filename": "참가자 건강 상태는 대표자 면담에서 확인함"}, {"doc_type": "plan"}),
    ("inbox.ingested", {"files": ["가상_신청서.hwpx", "참가자 상담 기록: 별도 보관"]}, {}),
    ("eval.reviewer", {"name": "참가자 상담 기록: 대표자가 희귀질환을 알림"}, {}),
    # an earlier revision (J-9): a source is a file name or a practice label; a folder name or a phrase is coded (this was kept)
    ("case.created", {"source": "가상 제출서류 폴더", "files": 3}, {"files": 3}),
])
def test_values_outside_their_vocabulary_are_dropped(action, detail, kept):
    """reviewer A 4: `_code` checked characters and length, not membership: a verdict, an override's verdict and a refusal
    reason spelled like a code survived, and `_scrubbed` called the record clean."""
    got = store.sanitise_audit(action, detail)
    assert got == {**kept, "migrated": "scrubbed"}, got
    assert PARTICIPANT not in json.dumps(got) and "참가자" not in json.dumps(got, ensure_ascii=False)
    assert store._scrubbed(action, json.dumps(detail, ensure_ascii=False)) == got  # noqa: SLF001 - not «clean»


@pytest.mark.parametrize("action, detail", [
    ("judgment.override", {"verdict": "met", "machine_verdict": "defer", "previous": None, "guard": "scan",
                           "judgment_id": 3, "has_note": True}),
    ("judgment.override_dropped", {"old_machine": "defer", "new_machine": "met", "override": {"verdict": "met"},
                                   "changed": ["reason", "deciding"]}),
    ("opinion.confirm_refused", {"reasons": ["undecided", "uncited"]}),
    ("doc.reread_failed", {"code": "parse_failed", "docs": ["d_0123456789ab"]}),
    ("opinion.confirmed", {"items": 3, "input_rev": 4, "run_id": "r_0123456789ab", "stale": False}),
    ("error", {"kind": "JSONDecodeError"}), ("error", {"kind": "CaseBusy"}), ("error", {"kind": "KordocUnavailable"}),
    ("net.blocked", {"kind": "https.request", "source": "node", "caller": "", "at": "2026-11-03 10:00:00"}),
    ("net.blocked", {"kind": "connect", "source": "python", "caller": "docassist.llm:LLM.<locals>.post",
                     "at": "2026-11-03 10:00:00"}),
    ("case.created", {"source": "제출서류_2026-0731.zip", "files": 3}),
    ("case.created", {"source": "가상 사례 · 제출서류_2026-0731.zip", "files": 3}),   # a practice case's label
    ("case.supplement", {"source": "추가제출_2026-0731.zip 외 2개", "files": 3}),
    ("file.duplicate_skipped", {"rel_path": "2026-7001/첨부/행사계획서.hwpx", "same_as": "행사계획서.hwpx",
                                "sha256": "ab" * 32}),
    ("autofill.fill", {"batch": "af_0123456789ab", "fieldmap": "mock_v1", "entries": 2, "filled": 1, "flag": 0,
                       "empty": 1, "no_attachment": 0, "refused": 0}),
    ("eval.reviewer", {"name": "김가상"}),
])
def test_values_inside_their_vocabulary_pass_unchanged(action, detail):
    assert store.sanitise_audit(action, detail) == detail
    assert store._scrubbed(action, json.dumps(detail, ensure_ascii=False)) is None  # noqa: SLF001


def _raw_audit(action: str, detail: dict, case_id: str = "c_legacy") -> None:
    store.execute("INSERT INTO audit(ts, actor, action, case_id, target, detail_json) VALUES (?,?,?,?,?,?)",
                  (store.now(), "system", action, case_id, "t", json.dumps(detail, ensure_ascii=False)))


def test_a_v3_folder_runs_the_v4_migration(home):
    """The three records of reviewer A 4, in a folder the an earlier revision migration (v3) had marked clean."""
    rows = [("judgment.override", {"verdict": PARTICIPANT}), ("judgment.override_dropped", {"override": {"verdict": PARTICIPANT}}),
            ("opinion.confirm_refused", {"reasons": [PARTICIPANT]})]
    for action, detail in rows:
        _raw_audit(action, detail)
    store.execute("DELETE FROM store_meta")
    store.execute("INSERT INTO store_meta(key, value) VALUES ('audit_scrub_v3', '1')")
    store.init_db()
    got = [json.loads(r["detail_json"]) for r in store.rows("SELECT detail_json FROM audit WHERE case_id='c_legacy' "
                                                             "ORDER BY id")]
    assert got == [{"migrated": "scrubbed"}, {"override": {}, "migrated": "scrubbed"}, {"migrated": "scrubbed"}]
    assert store.AUDIT_SCRUB == "audit_scrub_v5"  # an earlier revision: v5 (J-9); a v3 folder runs it as a v4 folder does
    assert store.row("SELECT 1 AS x FROM store_meta WHERE key=?", (store.AUDIT_SCRUB,))
    shown = json.dumps(store.list_audit("c_legacy"), ensure_ascii=False)
    assert PARTICIPANT not in shown


# ---- I-5: the static check of every audit call (reviewer B residual 6; the review's «tests that do not test») ------------

def _modules() -> dict[str, ast.Module]:
    return {p.name: ast.parse(p.read_text(encoding="utf-8")) for p in sorted(PKG.rglob("*.py"))}


def _functions(mods: dict[str, ast.Module]) -> dict[str, ast.FunctionDef]:
    out: dict[str, ast.FunctionDef] = {}
    for mod in mods.values():
        for node in ast.walk(mod):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                out.setdefault(node.name, node)
    return out


def _parents(tree: ast.AST) -> dict[ast.AST, ast.AST]:
    return {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}


def _enclosing(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> ast.AST:
    while node in parents and not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        node = parents[node]
    return node


def _keys(expr: ast.AST, scope: ast.AST, mods: dict[str, ast.Module], funcs: dict[str, ast.FunctionDef],
          depth: int = 0) -> set[str]:
    """The keys a `**expr` expansion can carry, read from the code: a dict literal, a dict comprehension over a mapping
    («{k: v for k, v in counts.items}»), a name assigned in the function (with keys added by «name["k"] = …»), a loop
    variable over a list that the code fills with `.append(…)`, a function's returned dict, and «x["detail"]» of those."""
    if depth > 6:
        raise AssertionError(f"cannot resolve {ast.unparse(expr)}")
    if isinstance(expr, ast.Dict):
        return {k.value for k in expr.keys if isinstance(k, ast.Constant)}
    if isinstance(expr, ast.DictComp):
        it = expr.generators[0].iter
        if isinstance(it, ast.Call) and isinstance(it.func, ast.Attribute) and it.func.attr == "items":
            return _keys(it.func.value, scope, mods, funcs, depth + 1)
    if isinstance(expr, ast.Subscript) and isinstance(expr.slice, ast.Constant):
        for d in _dicts(expr.value, scope, mods, funcs, depth + 1):
            for k, v in zip(d.keys, d.values):
                if isinstance(k, ast.Constant) and k.value == expr.slice.value:
                    return _keys(v, scope, mods, funcs, depth + 1)
    if isinstance(expr, (ast.Name, ast.Call)):
        out: set[str] = set()
        for d in _dicts(expr, scope, mods, funcs, depth + 1):
            out |= {k.value for k in d.keys if isinstance(k, ast.Constant)}
        if isinstance(expr, ast.Name):  # name["k"] = … in the same function
            for node in ast.walk(scope):
                if isinstance(node, ast.Assign):
                    for t in node.targets:
                        if (isinstance(t, ast.Subscript) and isinstance(t.value, ast.Name) and t.value.id == expr.id
                                and isinstance(t.slice, ast.Constant)):
                            out.add(t.slice.value)
        if out:
            return out
    raise AssertionError(f"cannot resolve {ast.unparse(expr)}")


def _dicts(expr: ast.AST, scope: ast.AST, mods: dict[str, ast.Module], funcs: dict[str, ast.FunctionDef],
           depth: int) -> list[ast.Dict]:
    """The dict literals an expression can stand for (see `_keys`)."""
    if isinstance(expr, ast.Dict):
        return [expr]
    if isinstance(expr, ast.Call):
        name = expr.func.attr if isinstance(expr.func, ast.Attribute) else getattr(expr.func, "id", "")
        f = funcs.get(name)
        if f is None:
            return []
        return [d for node in ast.walk(f) if isinstance(node, ast.Return) and node.value is not None
                for d in _dicts(node.value, f, mods, funcs, depth + 1)]
    if isinstance(expr, ast.Name):
        found: list[ast.Dict] = []
        for node in ast.walk(scope):
            if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == expr.id for t in node.targets):
                found += _dicts(node.value, scope, mods, funcs, depth + 1)
            if isinstance(node, ast.For) and isinstance(node.target, ast.Name) and node.target.id == expr.id:
                # a loop over a list the code fills: every «<list>.append(x)» anywhere in the package
                it = node.iter
                attr = it.attr if isinstance(it, ast.Attribute) else getattr(it, "id", "")
                for mod in mods.values():
                    for call in ast.walk(mod):
                        if (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                                and call.func.attr == "append" and call.args
                                and (getattr(call.func.value, "attr", None) == attr
                                     or getattr(call.func.value, "id", None) == attr)):
                            found += _dicts(call.args[0], _enclosing(call, _parents(mod)), mods, funcs, depth + 1)
        return found
    return []


AUDIT_HELPERS = {"_refuse_busy": 1}   # helper -> index of its action argument (writes «reasons»)


def _audit_calls() -> list[tuple[str, str, ast.Call, ast.AST, str]]:
    """Every audit call with a literal action: (module, action, call, enclosing function, kind: «audit» | helper)."""
    mods = _modules()
    out = []
    for name, mod in mods.items():
        parents = _parents(mod)
        for node in ast.walk(mod):
            if not isinstance(node, ast.Call):
                continue
            f = node.func
            fname = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")
            if fname == "audit" and node.args and isinstance(node.args[0], ast.Constant):
                out.append((name, node.args[0].value, node, _enclosing(node, parents), "audit"))
            elif fname in AUDIT_HELPERS and len(node.args) > AUDIT_HELPERS[fname] \
                    and isinstance(node.args[AUDIT_HELPERS[fname]], ast.Constant):
                out.append((name, node.args[AUDIT_HELPERS[fname]].value, node, _enclosing(node, parents), fname))
    return out


def test_every_audit_call_writes_allowed_fields_and_values():
    """reviewer B residual 6 / reviewer A (tests that do not test): the check read field names only and trusted a hand copy of
    the expanded dictionaries. Now: every literal action is known, every field (expansions resolved from the code)
    is allowed, and every literal value passes its field's shape."""
    mods, funcs = _modules(), _functions(_modules())
    calls = _audit_calls()
    assert len(calls) > 40, len(calls)
    seen_expansions = 0
    for module, action, call, scope, kind in calls:
        assert action in store.AUDIT_FIELDS, (module, action)
        allowed = {**store.AUDIT_FIELDS[action], **store._ANY_ACTION}  # noqa: SLF001
        if kind != "audit":
            assert "reasons" in allowed, (module, action)
            continue
        for k in call.keywords:
            if k.arg == "actor":
                continue
            if k.arg is None:  # **expansion: its keys from the code
                names = _keys(k.value, scope, mods, funcs)
                seen_expansions += 1
                assert names and names <= set(allowed), (module, action, ast.unparse(k.value), names - set(allowed))
                continue
            assert k.arg in allowed, (module, action, k.arg)
            try:
                value = ast.literal_eval(k.value)
            except ValueError:
                continue  # computed at run time: the sanitiser checks it when the record is written
            ok, _, lost = store._fit(allowed[k.arg], value)  # noqa: SLF001
            assert ok and not lost, (module, action, k.arg, value)
    assert seen_expansions >= 4  # autofill summary and counts, a duplicate note, the supplement counts


def test_the_judge_drop_record_is_resolved_from_the_code():
    mods, funcs = _modules(), _functions(_modules())
    scope = next(n for n in ast.walk(mods["judge.py"]) if isinstance(n, ast.FunctionDef) and n.name == "run_case")
    expansion = next(k.value for node in ast.walk(scope) if isinstance(node, ast.Call)
                     and getattr(node.func, "attr", "") == "audit" for k in node.keywords if k.arg is None)
    keys = _keys(expansion, scope, mods, funcs)
    assert keys == {"old_machine", "new_machine", "override", "changed"}
    assert keys <= set(store.AUDIT_FIELDS["judgment.override_dropped"])


def _literal_args(fname: str, index: int, mods: dict[str, ast.Module]) -> set[str]:
    """String literals passed as argument `index` of every call to `fname` (a list literal contributes its items)."""
    out: set[str] = set()
    for mod in mods.values():
        for node in ast.walk(mod):
            if isinstance(node, ast.Call):
                f = node.func
                if (f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")) != fname or len(node.args) <= index:
                    continue
                a = node.args[index]
                if isinstance(a, ast.Constant) and isinstance(a.value, str):
                    out.add(a.value)
                elif isinstance(a, ast.List):
                    out |= {e.value for e in a.elts if isinstance(e, ast.Constant)}
    return out


def test_the_vocabularies_are_the_codes_the_program_writes():
    """Each finite vocabulary is read back from the code that writes its values, so a new code fails here before the
    sanitiser drops it."""
    mods = _modules()
    # refusal and blocker codes: the gate's {"code": …}, «reasons=[…]», _refuse / _refuse_ack / verify refuse codes
    found = {"busy"}  # _refuse_busy
    for node in ast.walk(mods["opinion.py"]):
        if isinstance(node, ast.Dict):
            for k, v in zip(node.keys, node.values):
                if isinstance(k, ast.Constant) and k.value == "code" and isinstance(v, ast.Constant):
                    found.add(v.value)
    found |= _literal_args("_refuse", 3, mods) | _literal_args("_refuse_ack", 3, mods) | _literal_args("refuse", 2, mods)
    for _, _, call, _, kind in _audit_calls():
        for k in call.keywords:
            if k.arg == "reasons" and isinstance(k.value, ast.List):
                found |= {e.value for e in k.value.elts if isinstance(e, ast.Constant)}
    for node in ast.walk(mods["opinion.py"]):  # blockers written from a loop over («code», …) tuples
        if (isinstance(node, ast.For) and isinstance(node.target, ast.Tuple) and node.target.elts
                and getattr(node.target.elts[0], "id", "") == "code" and isinstance(node.iter, ast.Tuple)):
            found |= {t.elts[0].value for t in node.iter.elts
                      if isinstance(t, ast.Tuple) and isinstance(t.elts[0], ast.Constant)}
    assert found == models.REFUSAL_CODES, found ^ models.REFUSAL_CODES
    # change reasons: every code basis_changes can return
    base = {"verdict": "met", "guard": None, "reason": "a", "deciding": "v3:1", "ocr_docs": ["d"], "evidence": [["d", 1]]}
    other = {"verdict": "defer", "guard": "scan", "reason": "b", "deciding": "v3:2", "ocr_docs": ["e"],
             "evidence": [["e", 1]]}
    legacy = {**other, "deciding": None}
    got = set(judge.basis_changes(base, other)) | set(judge.basis_changes({**base, "deciding": None}, legacy)) \
        | set(judge.basis_changes(None, other))
    assert got == models.CHANGE_CODES
    # guards: every «guard="…"» and «.guard = "…"» in rules and judge
    guards = set()
    for name in ("rules.py", "judge.py"):
        for node in ast.walk(mods[name]):
            if isinstance(node, ast.keyword) and node.arg == "guard" and isinstance(node.value, ast.Constant):
                guards.add(node.value.value)
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant) and any(
                    isinstance(t, ast.Attribute) and t.attr == "guard" for t in node.targets):
                guards.add(node.value.value)
            if isinstance(node, ast.IfExp) and all(isinstance(x, ast.Constant) for x in (node.body, node.orelse)):
                vals = {node.body.value, node.orelse.value}
                if vals & {"scan", "missing", "merged"}:
                    guards |= vals
    assert {g for g in guards if g} == models.GUARDS, guards
    # model states, pairing refusals, opinion kinds, re-read codes
    states = {n.value.elts[0].value if isinstance(n.value, ast.Tuple) else n.value.value
              for n in ast.walk(mods["model_server.py"]) if isinstance(n, ast.Assign)
              and any(isinstance(t, ast.Tuple) and isinstance(t.elts[0], ast.Name) and t.elts[0].id == "state"
                      or isinstance(t, ast.Name) and t.id == "state" for t in n.targets)
              and (isinstance(n.value, ast.Constant) or isinstance(n.value, ast.Tuple)
                   and isinstance(n.value.elts[0], ast.Constant))}
    assert states == models.MODEL_STATES, states
    exchange = next(n for n in ast.walk(mods["autofill.py"]) if isinstance(n, ast.FunctionDef) and n.name == "exchange")
    assert {r.value.value for r in ast.walk(exchange) if isinstance(r, ast.Return)} - {"ok"} == models.PAIR_REFUSALS
    draft = next(n for n in ast.walk(mods["opinion.py"]) if isinstance(n, ast.FunctionDef) and n.name == "draft")
    named = [a.arg for a in draft.args.args]
    defaults = dict(zip(named[len(named) - len(draft.args.defaults):], draft.args.defaults))
    kinds = {defaults["kind"].value}
    for mod in mods.values():
        for node in ast.walk(mod):
            if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "draft":
                kinds |= {k.value.value for k in node.keywords if k.arg == "kind" and isinstance(k.value, ast.Constant)}
    assert kinds == models.OPINION_KINDS, kinds
    assert _literal_args("_reread_failed", 2, mods) == models.REREAD_CODES


def test_the_offline_guard_kinds_are_known():
    """Every kind the Python and the node guard can refuse is in NET_KINDS (net.blocked records keep it)."""
    mods = _modules()
    kinds = _literal_args("_block", 0, mods) | {"node", "node.unreadable"}  # kordoc_bridge's defaults for node reports
    js = (PKG / "guards" / "offline-guard.cjs").read_text(encoding="utf-8")
    kinds |= set(re.findall(r'wrap(?:Outer|Request|DnsCallback|DnsPromise)\([\w.]+,\s*"[^"]*",\s*"([a-z.]+)"', js))
    kinds |= set(re.findall(r'refuse\("([a-z.]+)"', js))
    kinds |= {"dns.reverse", "dns.resolve"}  # chosen by a ternary in the guard
    assert kinds <= models.NET_KINDS, kinds - models.NET_KINDS
    assert models.NET_KINDS <= kinds, models.NET_KINDS - kinds


def test_a_workflow_writes_only_conforming_records(client):
    """Nearby: the records an ordinary case writes, refusals included, carry no «migrated» mark."""
    use_table(keep={"C-03"})
    cid, _ = insurance_case(50_000_000, ocr=False)
    judge.run_case(cid)
    view = client.post(f"/api/cases/{cid}/opinion/draft").json()["opinion"]
    client.post(f"/api/cases/{cid}/opinion/ack", json={"version": view["version"] + 5, "seen": view["seen"]})
    client.post(f"/api/cases/{cid}/documents/verify", json={})
    client.post(f"/api/cases/{cid}/opinion/confirm", json={"version": view["version"], "seen": view["seen"]})
    listed = store.list_audit(cid)
    assert len(listed) >= 4 and all("migrated" not in a["detail"] for a in listed), listed


# ---- I-8: «원본 확인함» names what it acknowledges (reviewer B 4; probe h1) --------------------------------------------------

NAMES = ["행사계획서_붙임1.hwp", "행사계획서_붙임2.hwp", "행사계획서_붙임3.hwp", "행사계획서_붙임4.hwp",
         "행사계획서_붙임5.hwp"]


def _unreadable_case(client, names: list[str]) -> tuple[str, list[str], dict]:
    use_table(keep={"C-03"})
    cid, _ = insurance_case(100_000_000, ocr=False)
    ids = [store.add_document(cid, filename=n, doc_type="plan", parse_ok=0, page_count=0, file_type="hwp",
                              parse_error="문서를 읽지 못했습니다.") for n in names]
    judge.run_case(cid)
    view = client.post(f"/api/cases/{cid}/opinion/draft").json()["opinion"]
    return cid, ids, view


def _blocker(view: dict, code: str = "unreadable") -> dict:
    return next(b for b in view["confirm_gate"]["blockers"] if b["code"] == code)


@pytest.mark.parametrize("n", [1, 3, 5])
def test_the_gate_names_every_file_it_acknowledges(client, n):
    """reviewer B 4 (h1): three unreadable files, the gate named one («… 외 2건») and the button acknowledged all three."""
    cid, ids, view = _unreadable_case(client, NAMES[:n])
    b = _blocker(view)
    assert all(name in b["message"] for name in NAMES[:n]) and "외" not in b["message"]
    assert [f["filename"] for f in b["files"]] == NAMES[:n] and [f["id"] for f in b["files"]] == b["docs"] == ids
    assert b["lead"].startswith(f"읽지 못한 서류 {n}건")
    r = client.post(f"/api/cases/{cid}/documents/verify", json={"doc_ids": b["docs"], "rev": view["input_rev"]})
    assert r.status_code == 200 and sorted(r.json()["verified"]) == sorted(ids)
    assert "unreadable" not in codes(client.get(f"/api/cases/{cid}/opinion").json()["opinion"])


def test_the_pane_lists_the_files_and_folds_a_long_list():
    """The pane builds the list with DA.text.gateFiles (text.js); tests/test_d12g_guards.py renders it in node
    and checks the ids the button sends against the files listed (reviewer B: this test only read the source)."""
    pane = (PKG / "web" / "js" / "opinion.js").read_text(encoding="utf-8")
    pane += (PKG / "web" / "js" / "text.js").read_text(encoding="utf-8")
    assert "b.files" in pane and "files.slice(0, 3)" in pane and "더 보기" in pane and "b.lead" in pane


def test_a_replay_is_a_no_op(client):
    """reviewer B 4: a repeated press (double click, a second window) answered 409 «서류가 바뀌었습니다»."""
    cid, ids, view = _unreadable_case(client, NAMES[:3])
    body = {"doc_ids": _blocker(view)["docs"], "rev": view["input_rev"]}
    assert client.post(f"/api/cases/{cid}/documents/verify", json=body).status_code == 200
    r = client.post(f"/api/cases/{cid}/documents/verify", json=body)
    assert r.status_code == 200 and r.json()["verified"] == [], r.json()
    judge.run_case(cid)  # a replay after a re-judgment changes nothing either
    r = client.post(f"/api/cases/{cid}/documents/verify", json=body)
    assert r.status_code == 200 and r.json()["verified"] == []
    assert audits(cid, "doc.verify_refused") == []
    assert len(audits(cid, "doc.provenance_verified")) == 1


def test_a_revision_only_change_says_the_judgment_changed(client):
    """reviewer B 4: a press after a plain «다시 판정» (no document changed) said «화면을 연 뒤 서류가 바뀌었습니다»."""
    cid, ids, view = _unreadable_case(client, NAMES[:2])
    body = {"doc_ids": _blocker(view)["docs"], "rev": view["input_rev"]}
    judge.run_case(cid)  # the revision moves, the documents stay
    r = client.post(f"/api/cases/{cid}/documents/verify", json=body)
    assert r.status_code == 409 and r.json()["code"] == "changed"
    assert r.json()["error"] == judge.VERIFY_REJUDGED_MSG and "판정이 바뀌었습니다" in r.json()["error"]
    store.add_document(cid, filename="행사계획서_붙임9.hwp", doc_type="plan", parse_ok=0, page_count=0, file_type="hwp",
                       version=2, supersedes=ids[0])  # nearby: a document changed
    r = client.post(f"/api/cases/{cid}/documents/verify", json=body)
    assert r.status_code == 409 and r.json()["error"] == judge.VERIFY_CHANGED_MSG and "서류가 바뀌었습니다" in r.json()["error"]
    assert all(store.get_document(i)["verified_by"] is None for i in ids)
