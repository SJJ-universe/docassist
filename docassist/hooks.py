"""Startup/shutdown hooks so modules (folder watcher, model server manager) can run
background work without editing app.py. Register at import time of your routes module."""

from __future__ import annotations

from typing import Callable

_startup: list[Callable[[], None]] = []
_shutdown: list[Callable[[], None]] = []


def on_startup(fn: Callable[[], None]) -> Callable[[], None]:
    if fn not in _startup:
        _startup.append(fn)
    return fn


def on_shutdown(fn: Callable[[], None]) -> Callable[[], None]:
    if fn not in _shutdown:
        _shutdown.append(fn)
    return fn


def run_startup() -> None:
    for fn in _startup:
        fn()


def run_shutdown() -> None:
    for fn in reversed(_shutdown):
        try:
            fn()
        except Exception:  # noqa: BLE001 - shutdown must continue
            pass
