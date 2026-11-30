"""Runtime settings.

Resolution order for every value: environment variable -> default.
Paths default to a data folder next to the executable (frozen build) or
`<repo>/.data` (development), so the tool works without any setup.

Frozen build (DocAssist.exe): the data folder is `<exe dir>/DocAssist_data` when that folder
can be written, else `%LOCALAPPDATA%/DocAssist/data` (e.g. the exe sits on a read-only share or
under Program Files). `DOCASSIST_HOME` overrides both.
"""

from __future__ import annotations

import os
import secrets
import sys
from dataclasses import dataclass, field
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent
APP_NAME = "DocAssist"
DATA_DIR_NAME = "DocAssist_data"


def _app_root() -> Path:
    """Directory that holds bundled resources (vendor/, criteria/, web/)."""
    if getattr(sys, "frozen", False):  # PyInstaller one-file build
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    return PACKAGE_DIR.parent


def local_appdata() -> Path:
    return Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))


def writable_dir(d: Path) -> bool:
    """True when `d` exists (or can be created) and a file can be written in it."""
    try:
        d.mkdir(parents=True, exist_ok=True)
        probe = d / f".write_probe_{os.getpid()}"
        probe.write_bytes(b"")
        probe.unlink()
        return True
    except OSError:
        return False


def resolve_frozen_home(exe_dir: Path) -> Path:
    preferred = Path(exe_dir) / DATA_DIR_NAME
    if writable_dir(preferred):
        return preferred
    return local_appdata() / APP_NAME / "data"


def _default_home() -> Path:
    if getattr(sys, "frozen", False):
        return resolve_frozen_home(Path(sys.executable).resolve().parent)
    return PACKAGE_DIR.parent / ".data"


def _home_from_env() -> Path:
    # only probe (and create) the default folder when DOCASSIST_HOME is not set
    env = os.environ.get("DOCASSIST_HOME")
    return Path(env) if env else _default_home()


APP_ROOT = _app_root()


@dataclass
class Settings:
    home: Path = field(default_factory=lambda: _home_from_env())
    host: str = "127.0.0.1"  # never change: loopback only
    port: int = int(os.environ.get("DOCASSIST_PORT", "8765"))
    token: str = field(default_factory=lambda: os.environ.get("DOCASSIST_TOKEN") or secrets.token_urlsafe(24))

    # document engine (kordoc, MIT)
    node_exe: str = os.environ.get("DOCASSIST_NODE", "")
    kordoc_cli: str = os.environ.get("DOCASSIST_KORDOC", "")

    # judgment model server (llama-server / vLLM, OpenAI-compatible, loopback only)
    llm_base_url: str = os.environ.get("DOCASSIST_LLM_URL", "http://127.0.0.1:8081/v1")
    llm_model: str = os.environ.get("DOCASSIST_LLM_MODEL", "local-judge")
    judge_threshold: float = float(os.environ.get("DOCASSIST_JUDGE_THRESHOLD", "0.80"))

    criteria_file: str = os.environ.get("DOCASSIST_CRITERIA", "example_event_v0.yaml")

    def __post_init__(self) -> None:
        self.home = Path(self.home)

    @property
    def db_path(self) -> Path:
        return self.home / "docassist.sqlite3"

    @property
    def files_dir(self) -> Path:
        """Working copies of ingested files. Originals are never modified."""
        return self.home / "files"

    @property
    def inbox_dir(self) -> Path:
        """Watched download folder. Files dropped here are ingested automatically."""
        return Path(os.environ.get("DOCASSIST_INBOX", self.home / "inbox"))

    @property
    def exports_dir(self) -> Path:
        return self.home / "exports"

    @property
    def logs_dir(self) -> Path:
        return self.home / "logs"

    @property
    def session_file(self) -> Path:
        """Written by the launcher while the server runs: pid, port, token, version, started_at."""
        return self.home / "session.json"

    @property
    def criteria_dir(self) -> Path:
        return APP_ROOT / "docassist" / "criteria"

    @property
    def web_dir(self) -> Path:
        return APP_ROOT / "docassist" / "web"

    def ensure_dirs(self) -> None:
        for p in (self.home, self.files_dir, self.inbox_dir, self.exports_dir):
            p.mkdir(parents=True, exist_ok=True)


_settings: Settings | None = None


def get_settings() -> Settings:
    global _settings
    if _settings is None:
        _settings = Settings()
    return _settings


def set_settings(s: Settings) -> None:
    """Used by tests to point the app at a temporary home."""
    global _settings
    _settings = s
