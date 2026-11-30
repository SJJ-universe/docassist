"""Text recognised from a scanned area must be flagged in the store (C-05 depends on it)."""

from __future__ import annotations

from docassist import pipeline, store


def test_scanned_table_is_flagged_as_ocr(home, samples):
    cid = pipeline.ingest([samples["case_0731"]], samples["case_0731"].name)[0]
    sched = [d for d in store.list_documents(cid) if d["doc_type"] == "schedule"][0]
    blocks = store.list_blocks(sched["id"])
    ocr = [b for b in blocks if b["styled"] == 0]
    assert len(ocr) == 1, [b["text"][:40] for b in ocr]
    assert ocr[0]["page"] == 2 and ocr[0]["kind"] == "table"
    assert 0.5 < ocr[0]["ocr_conf"] <= 1.0
    # ordinary text and the digitally drawn tables keep their normal flag
    assert sum(1 for b in blocks if b["styled"] == 1) == len(blocks) - 1
    plan = [d for d in store.list_documents(cid) if d["doc_type"] == "plan"][0]
    assert all(b["styled"] == 1 for b in store.list_blocks(plan["id"]))


def test_old_data_folder_gets_new_columns(home):
    """A data folder created before the OCR columns existed is migrated on start."""
    with store.connect() as c:
        c.execute("DROP TABLE blocks")
        c.execute("CREATE TABLE blocks (id INTEGER PRIMARY KEY AUTOINCREMENT, doc_id TEXT, page INTEGER,"
                  " seq INTEGER, kind TEXT, text TEXT, table_json TEXT, bbox_json TEXT)")
    store.init_db()
    cols = {r["name"] for r in store.rows("PRAGMA table_info(blocks)")}
    assert {"styled", "ocr_conf"} <= cols
