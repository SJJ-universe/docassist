"""Background judging of model items (판정 모델 항목을 뒤에서 판정).

Why: on a CPU-only office PC the local judgment model takes 10-35 s per case (2-3 model items), while
parsing, OCR and rules take 2-5 s. With background mode on, `judge.run_case` decides rule items and the
short cuts at once and stores a placeholder for each model item that would ask the model (verdict defer,
`pending: true`, reason «판정 모델이 판정하는 중»). The case opens after the rules; this module's worker
then asks the model and writes each result into the same judgment row, so a screen refresh shows it.

Mode: OFF by default, so library calls, the evaluation harness and the tests stay synchronous. The app
launcher (`docassist/__main__.py`) turns it on at start unless DOCASSIST_MODEL_BACKGROUND=0 (then
`settle_leftovers` runs at start instead). Tests turn it on with `enable`, wait with `wait_idle` and
turn it off with `disable`.

Worker rules
  - one daemon thread, one FIFO of (case_id, run_id), one case at a time: the model server has one slot
  - a job stops as soon as it is no longer live: its run is not the case's latest run any more, the case's
    work was cancelled (`cancel`: a new run of the case or a supplement started), or the queue is stopping.
    Checked before each model call and again before each write, the write check under the store lock
  - the case's input revision must still be the one the run was made for, checked under the same lock
    as the write: a model result for documents that are being (or were) replaced is never published. When the
    input moved on and no new run replaced the job's run (a re-judgment that failed after it had started), its
    pending rows become 판단 유보 «… 다시 판정» for a person (`_close_outdated`, a carried reviewer decision stays
    with the reading it was made against), so nothing stays 판정 중 for ever; the reason names a failed supplement
    or re-judgment when that is what moved the input (`note_failure`)
  - while the model server is still starting, wait (poll every second, give up after 15 minutes); once a job
    has given up, later jobs do not wait again for the same start of the server (until it has left the
    loading state or was started again): their items defer with the usual reason
  - a run that cancelled the case's work and then failed calls resume(case_id): the latest run's pending
    items are queued again (only while the queue accepts work)
  - every pending item goes through judge.evaluate_item, so an offline or missing model gives the usual
    판단 유보 reasons and one failing item never stops the others; a job that fails outside that (context,
    criteria table, database) finishes its run's still-pending rows as 판단 유보 instead of leaving them
    (not the reading a carried reviewer override was made against: the override is dropped, audited, and the
    confirm gate asks the reviewer again, judge.finish_pending)
  - enable queues every case whose latest run still has pending items (the program was closed mid-way)
  - accepting: only between enable and disable. A submit outside that is a no-op; the rows stay
    pending in the database and are queued at the next enable
  - after disable returns nothing more is written: an answer that arrives later is dropped and the item
    stays pending until the next start
"""

from __future__ import annotations

import logging
import os
import threading
import time
from collections import deque

from . import safelog, store

log = logging.getLogger("docassist.model_queue")

ENV = "DOCASSIST_MODEL_BACKGROUND"
START_WAIT_S = 15 * 60   # longest wait for a model server that is still loading
POLL_S = 1.0

_cond = threading.Condition()
_queue: deque[tuple[str, str, int]] = deque()   # (case_id, run_id, the case's cancel mark at submit)
_active = 0              # jobs being processed right now
_enabled = False
_accepting = False
_worker: threading.Thread | None = None
_stop: threading.Event | None = None
_marks: dict[str, int] = {}   # case_id -> cancel generation (bumped by cancel)


def wanted() -> bool:
    """Whether the app turns background mode on at launch (DOCASSIST_MODEL_BACKGROUND=0 keeps it off)."""
    return os.environ.get(ENV, "1").strip() != "0"


def enabled() -> bool:
    return _enabled


def enable(requeue: bool = True) -> None:
    """Turn background mode on, accept jobs, start the worker and queue cases left pending earlier."""
    global _enabled, _accepting, _gave_up
    with _cond:
        _enabled = _accepting = True
        _gave_up = False  # a new session waits for its model server again
        _ensure_worker()
    if requeue:
        try:
            requeue_pending()
        except Exception as e:  # noqa: BLE001 - a start-up chore must never stop the program
            log.error("could not re-queue pending model items: %s", safelog.describe(e))


def disable(timeout: float = 5.0) -> None:
    """Turn background mode off: stop accepting, drop the queue and stop the worker. When this returns no
    write of the worker can land any more (a write in progress has finished). Waits up to `timeout` seconds
    for the thread itself (0 = do not wait; it may still be inside a model call, whose answer is dropped)."""
    global _enabled, _accepting, _worker, _stop
    with _cond:
        _enabled = _accepting = False
        worker, stop = _worker, _stop
        _worker, _stop = None, None
        _queue.clear()
        if stop is not None:
            stop.set()
        _cond.notify_all()
    with store._lock:  # noqa: SLF001 - the worker's last check and its write run under this lock
        pass
    if worker is not None and timeout > 0 and worker is not threading.current_thread():
        worker.join(timeout)


def _ensure_worker() -> None:
    """Start the worker thread if none runs. Caller holds _cond."""
    global _worker, _stop
    if _worker is not None and _worker.is_alive():
        return
    _stop = threading.Event()
    _worker = threading.Thread(target=_run, args=(_stop,), name="docassist-model-queue", daemon=True)
    _worker.start()


def submit(case_id: str, run_id: str) -> None:
    """Queue a run's pending items. A no-op while the queue does not accept (before enable, after
    disable): the rows stay pending and enable queues them."""
    with _cond:
        if not _accepting:
            return
        if not any(c == case_id and r == run_id for c, r, _ in _queue):
            _queue.append((case_id, run_id, _marks.get(case_id, 0)))
        _ensure_worker()
        _cond.notify_all()


def cancel(case_id: str) -> None:
    """A new run of the case starts: drop its queued jobs and stop the one in progress (the worker checks
    before each model call and before each write). A job submitted afterwards runs normally. A caller whose
    run then fails calls resume(case_id), so the old run's pending items get their job back."""
    with _cond:
        _marks[case_id] = _marks.get(case_id, 0) + 1
        if any(c == case_id for c, _, _ in _queue):
            keep = [j for j in _queue if j[0] != case_id]
            _queue.clear()
            _queue.extend(keep)
        _cond.notify_all()


def note_failure(case_id: str, kind: str | None) -> None:
    """A supplement, re-judgment or type change of the case failed (its caller re-raises): remember which, with the
    input revision it left behind, in the case meta (`failed_change`). A job of the old run that resumes after it
    and finds its input moved closes its rows saying what failed (`_outdated_reason`) instead of claiming documents
    changed while it judged. The record only speaks while the revision is still that one. Never raises."""
    try:
        store.merge_case_meta(case_id, failed_change={"kind": "supplement" if kind == "supplement" else "refresh",
                                                      "rev": store.input_rev(case_id)})
    except Exception as e:  # noqa: BLE001 - callers are re-raising their own error
        log.error("could not record the failed change of case %s: %s", case_id, safelog.describe(e))


def _outdated_reason(case_id: str) -> str:
    """Why the rows of a job whose input moved are closed: a failed supplement or re-judgment that moved it (and
    nothing since), else the documents or criteria changed while it judged."""
    from . import judge

    fc = ((store.get_case(case_id) or {}).get("meta") or {}).get("failed_change") or {}
    if isinstance(fc, dict) and fc.get("rev") == store.input_rev(case_id):
        return judge.SUPPLEMENT_FAILED_REASON if fc.get("kind") == "supplement" else judge.REFRESH_FAILED_REASON
    return judge.OUTDATED_RUN_REASON


def resume(case_id: str) -> bool:
    """After a run that cancelled the case's work failed: if the queue accepts work and the case's latest run
    still has pending items, queue that run again. Not accepting: they wait for the start-up re-queue (or the
    leftover settling) as always. Never raises (callers are re-raising their own error). True when queued. When the
    failed change had already moved the input revision, the resumed job does not ask the model: it closes the rows
    as 판단 유보 naming the failure (`_close_outdated`, note_failure), and the gate asks for «다시 판정»."""
    with _cond:
        if not _accepting:
            return False
    try:
        js = store.latest_judgments(case_id)
        if not any(j.get("pending") for j in js):
            return False
        submit(case_id, js[0]["run_id"])
        return True
    except Exception as e:  # noqa: BLE001 - e.g. the database is unusable: the next start re-queues
        log.error("could not resume background judging for case %s: %s", case_id, safelog.describe(e))
        return False


def requeue_pending() -> int:
    """Queue every case whose latest run still has pending items, oldest case first. Returns how many."""
    n = 0
    for c in reversed(store.list_cases()):
        js = store.latest_judgments(c["id"])
        if any(j.get("pending") for j in js):
            submit(c["id"], js[0]["run_id"])
            n += 1
    if n:
        log.info("re-queued %d case(s) with pending model items", n)
    return n


def settle_leftovers() -> int:
    """Background mode off at start: rows an earlier session left pending (closed before the model had
    decided them) become 판단 유보 with a reason that asks a person to judge, instead of staying 판정 중 for
    ever. Simpler and safe: nothing waits for a model. Returns how many rows were finished."""
    from . import judge

    n = 0
    try:
        for c in store.list_cases():
            with store._lock:  # noqa: SLF001
                for row in store.latest_judgments(c["id"]):
                    if row.get("pending"):  # no model verdict: a carried override is dropped (judge.finish_pending)
                        n += judge.finish_pending(c["id"], row["id"],
                                                  judge.unfinished_result(row, judge.LEFTOVER_REASON), decided=False)
    except Exception as e:  # noqa: BLE001 - a start-up chore must never stop the program
        log.error("could not finish the items left pending by an earlier session: %s", safelog.describe(e))
    if n:
        log.info("finished %d item(s) left pending by an earlier session", n)
    return n


def queued() -> list[tuple[str, str]]:
    with _cond:
        return [(c, r) for c, r, _ in _queue]


def wait_idle(timeout: float = 30.0) -> bool:
    """Block until nothing is queued or being judged (tests, checks). True when idle within `timeout`."""
    end = time.monotonic() + timeout
    with _cond:
        while _queue or _active:
            left = end - time.monotonic()
            if left <= 0:
                return False
            _cond.wait(left)
    return True


# ---- worker ------------------------------------------------------------------------------------------

def _run(stop: threading.Event) -> None:
    global _active
    while True:
        with _cond:
            while not _queue and not stop.is_set():
                _cond.wait()
            if stop.is_set():
                return
            case_id, run_id, mark = _queue.popleft()
            _active += 1
        try:
            _process(case_id, run_id, mark, stop)
        except Exception as e:  # noqa: BLE001 - the worker must outlive any one case
            # type and code locations only: an exception message can quote document text (safelog)
            log.error("background judging failed for case %s: %s", case_id, safelog.describe(e))
            try:
                store.audit("judge.background_error", case_id, run_id, actor="system", kind=type(e).__name__)
                _abandon(case_id, run_id, mark, stop)
            except Exception as e2:  # noqa: BLE001 - e.g. the database itself is unusable: the next start retries
                log.error("could not finish the pending items of case %s: %s", case_id, safelog.describe(e2))
        finally:
            with _cond:
                _active -= 1
                _cond.notify_all()


def _live(case_id: str, run_id: str, mark: int, stop: threading.Event) -> bool:
    """The job may still ask the model and write: not stopping, not cancelled, still the latest run. Callers check
    it under the store lock right before a write, together with `_current`."""
    return not stop.is_set() and _marks.get(case_id, 0) == mark and store.latest_run_id(case_id) == run_id


def _current(case_id: str, rev: int | None) -> bool:
    """The case's input is still the revision the run was made for (`rev`; None: a run written before runs
    recorded it). A supplement, a type change or a re-judgment bumps it before it changes anything, so a model
    result for documents that are being (or were) replaced is never published."""
    return rev is None or store.input_rev(case_id) == rev


def _same_table(run_fp: str | None, now_fp: str | None = None) -> bool:
    """The criteria table in use is still the one the run was made with (its recorded fingerprint; a run that
    recorded none is not compared). `now_fp`: a fingerprint already read; else the table active now is read."""
    if not run_fp:
        return True
    if now_fp is None:
        from . import judge

        try:
            now_fp = judge.criteria_fingerprint()
        except judge.CriteriaError:
            return False
    return now_fp == run_fp


def _run_rev(run_id: str) -> int | None:
    """The input revision a run was made for (None for a run written before runs recorded it)."""
    run = store.get_run(run_id)
    return None if not run or run.get("input_rev") is None else int(run["input_rev"])


def _close_outdated(case_id: str, run_id: str) -> int:
    """The latest run's input moved on and no new run replaced it (e.g. a re-judgment that failed after it had
    started): its pending rows become 판단 유보 «다시 판정» for a person (judge.OUTDATED_RUN_REASON) instead of a
    model answer for superseded documents, or staying 판정 중 for ever. A reviewer decision carried onto a
    placeholder stays with the reading it was made against (`machine_before`; the row is marked `superseded`, so
    the next run compares with that reading). Caller holds store._lock. Returns how many rows were closed."""
    from . import judge

    n = 0
    reason = _outdated_reason(case_id)
    for row in store.latest_judgments(case_id):
        if row.get("pending") and row["run_id"] == run_id:
            result = {**judge.unfinished_result(row, reason), "superseded": True}
            if row.get("reask"):
                result["reask"] = row["reask"]
            store.settle_judgment(row["id"], result, row.get("override"))
            n += 1
    if n:
        store.audit("judge.background_outdated", case_id, run_id, actor="system", items=n)
    return n


def _model_state() -> str:
    from . import model_server

    try:
        return str(model_server.manager.status().get("state") or "")
    except Exception:  # noqa: BLE001 - the state is advisory; evaluate reports a real problem itself
        return ""


def _model_started_at() -> float | None:
    """When the model server this program manages was (re)started; a new value means a new start."""
    from . import model_server

    return getattr(model_server.manager, "started_at", None)


# A job waited out START_WAIT_S for this start of the model server (its started_at): later jobs do not wait
# again for the same start, so N cases do not cost N x 15 minutes when the server hangs while loading.
_gave_up = False
_gave_up_on: float | None = None


def _wait_for_model(stop: threading.Event) -> None:
    """Wait while the model server is still loading, at most START_WAIT_S. After one job has waited out the
    limit, later jobs go straight on (evaluate_item then defers with the usual reason) until the server has
    left the loading state (e.g. ready) or was started again."""
    global _gave_up, _gave_up_on
    started = _model_started_at()
    if _gave_up and started == _gave_up_on and _model_state() == "starting":
        return
    _gave_up = False
    deadline = time.monotonic() + START_WAIT_S
    while _model_state() == "starting":
        if time.monotonic() >= deadline:
            _gave_up, _gave_up_on = True, started
            log.warning("model server still loading after %.0f s: model items are judged without waiting", START_WAIT_S)
            return
        if stop.wait(POLL_S):
            return


def _outdated(case_id: str, run_id: str, mark: int, stop: threading.Event, rev: int | None) -> bool:
    """Under the store lock: the job is still live but its run's input moved on: close its rows (`_close_outdated`)
    and tell the caller to stop. False when the input is still current."""
    with store._lock:  # noqa: SLF001
        if not _live(case_id, run_id, mark, stop) or _current(case_id, rev):
            return False
        _close_outdated(case_id, run_id)
        return True


def _process(case_id: str, run_id: str, mark: int, stop: threading.Event) -> None:
    from . import judge

    rev = _run_rev(run_id)
    if not _live(case_id, run_id, mark, stop) or _outdated(case_id, run_id, mark, stop, rev):
        return
    _wait_for_model(stop)
    if not _live(case_id, run_id, mark, stop) or _outdated(case_id, run_id, mark, stop, rev):
        return
    rows = [j for j in store.latest_judgments(case_id) if j.get("pending") and j["run_id"] == run_id]
    if not rows:
        return
    ctx = judge.build_context(case_id)
    run_fp = (store.get_run(run_id) or {}).get("criteria_fp")
    t0 = time.perf_counter()
    done = 0
    for row in rows:  # criteria order: rows were saved in that order
        if not _live(case_id, run_id, mark, stop) or _outdated(case_id, run_id, mark, stop, rev):  # before each call
            return
        if not _same_table(run_fp, ctx.criteria_fp):
            # another criteria table was applied (or an item edited) after the run was made: an item of the same id
            # there is another standard, so nothing is asked and the rows wait for «다시 판정»
            with store._lock:  # noqa: SLF001
                if _live(case_id, run_id, mark, stop):
                    _close_outdated(case_id, run_id)
            return
        result = judge.decide_pending(ctx, row)  # never raises: one failing item never stops the others
        with store._lock:  # noqa: SLF001 - the last checks and the write as one step (disable waits for it)
            if not _live(case_id, run_id, mark, stop):
                return
            if not _current(case_id, rev) or not _same_table(run_fp):
                # the answer is for superseded input or for another criteria table: never published
                _close_outdated(case_id, run_id)
                return
            done += judge.finish_pending(case_id, row["id"], result)
    store.audit("judge.background_done", case_id, run_id, actor="system", items=done,
                seconds=round(time.perf_counter() - t0, 2))


def _abandon(case_id: str, run_id: str, mark: int, stop: threading.Event) -> int:
    """A job failed outside the per-item handler: finish its run's still-pending rows as 판단 유보 for a person
    (same checks as a normal write), so nothing stays 판정 중 for ever."""
    from . import judge

    n = 0
    with store._lock:  # noqa: SLF001
        if not _live(case_id, run_id, mark, stop):
            return 0
        if not _current(case_id, _run_rev(run_id)):
            return _close_outdated(case_id, run_id)
        for row in store.latest_judgments(case_id):
            if row.get("pending") and row["run_id"] == run_id:
                # no model verdict: a carried override is dropped (judge.finish_pending)
                n += judge.finish_pending(case_id, row["id"], judge.unfinished_result(row), decided=False)
    return n
