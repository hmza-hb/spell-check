"""Shared test helpers: cached language manager and isolated temp data dirs."""

from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from spellcheck.language import LanguageManager  # noqa: E402

DATA_DIR = ROOT / "data"
_SHARED_MANAGER = None


def shared_manager() -> LanguageManager:
    """Load English once across test modules; other languages lazy-loaded on demand."""
    global _SHARED_MANAGER
    if _SHARED_MANAGER is None:
        _SHARED_MANAGER = LanguageManager(DATA_DIR)
    return _SHARED_MANAGER


def make_isolated_data_dir() -> Path:
    """Create a temporary directory whose dictionary files are symlinks to real
    data files (fast, no 7MB copies), but with its own writable custom_words.json.
    Caller should delete the returned directory with shutil.rmtree.
    """
    tmp = Path(tempfile.mkdtemp(prefix="spelltest_"))
    for p in DATA_DIR.iterdir():
        if p.name == "custom_words.json" or p.name.endswith(".tmp"):
            continue
        if p.is_file():
            (tmp / p.name).symlink_to(p.resolve())
    return tmp


def cleanup_dir(path: Path) -> None:
    shutil.rmtree(path, ignore_errors=True)
