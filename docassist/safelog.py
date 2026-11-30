"""Log records without document text.

An exception message can quote document text (a parser error naming a value, a model reply). So an exception is
logged as its type and the code locations it passed through (file:line), never its message, arguments or source
lines. `describe` is used by modules that log failures themselves (model_queue); `ScrubFilter` applies the same
to every record of a handler (the launcher's app.log), including tracebacks that libraries log (uvicorn's
«Exception in ASGI application»).
"""

from __future__ import annotations

import logging
import traceback
from pathlib import Path


def describe(e: BaseException | None) -> str:
    """«RuntimeError at judge.py:812 < model_queue.py:300»: the type and up to six frames, innermost first."""
    if e is None:
        return ""
    frames = traceback.extract_tb(e.__traceback__)[-6:]
    where = " < ".join(f"{Path(f.filename).name}:{f.lineno}" for f in reversed(frames))
    return type(e).__name__ + (f" at {where}" if where else "")


class ScrubFilter(logging.Filter):
    """Replaces a record's exception (and stack) by `describe`; the message itself is kept."""

    def filter(self, record: logging.LogRecord) -> bool:
        if record.exc_info:
            exc = record.exc_info[1] if isinstance(record.exc_info, tuple) else None
            record.msg = f"{record.getMessage()} [{describe(exc)}]"
            record.args = None
            record.exc_info = None
            record.exc_text = None
        record.stack_info = None
        return True
